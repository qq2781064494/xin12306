"""Source facts from Java AST and structured SQL/XML; parsing never executes project code."""

import json
import re
import xml.etree.ElementTree as ET


def java_facts(text):
    from tree_sitter import Language, Parser
    import tree_sitter_java
    raw = text.encode()
    tree = Parser(Language(tree_sitter_java.language())).parse(raw)

    def value(node):
        return raw[node.start_byte:node.end_byte].decode() if node else ""

    def descendants(node):
        yield node
        for child in node.named_children:
            yield from descendants(child)

    def annotations(node):
        result = {}
        modifiers = next((n for n in node.named_children if n.type == "modifiers"), None)
        if modifiers:
            for item in modifiers.named_children:
                if item.type not in {"annotation", "marker_annotation"}:
                    continue
                name = value(item.child_by_field_name("name")).split(".")[-1]
                arguments = item.child_by_field_name("arguments")
                fields = {}
                if arguments:
                    for arg in arguments.named_children:
                        key = value(arg.child_by_field_name("key")) if arg.type == "element_value_pair" else "value"
                        target = arg.child_by_field_name("value") if arg.type == "element_value_pair" else arg
                        values = [value(n) for n in descendants(target) if n.type == "string_literal"]
                        fields[key] = [json.loads(v) for v in values] if values else [value(target)]
                result[name] = fields
        return result

    package = next((value(n).removeprefix("package").rstrip(";").strip() for n in tree.root_node.named_children
                    if n.type == "package_declaration"), "")
    symbols, endpoints = [], []

    def visit(node, parents=()):
        is_type = node.type in {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
        name = value(node.child_by_field_name("name"))
        if is_type:
            parents = (*parents, name)
            qualified = ".".join(p for p in (package, *parents) if p)
            ann = annotations(node)
            symbols.append({"kind": "class", "name": name, "qualified": qualified,
                            "line_start": node.start_point.row+1, "line_end": node.end_point.row+1,
                            "metadata": {"declaration": node.type, "annotations": sorted(ann)}})
            body = node.child_by_field_name("body")
            if body:
                bases = ann.get("RequestMapping", {}).get("value", ann.get("RequestMapping", {}).get("path", [""]))
                controller = "RestController" in ann or "Controller" in ann
                for method in body.named_children:
                    if method.type not in {"method_declaration", "constructor_declaration"}:
                        visit(method, parents)
                        continue
                    method_name = value(method.child_by_field_name("name"))
                    parameters = method.child_by_field_name("parameters")
                    parameter_types = [value(p.child_by_field_name("type")) for p in parameters.named_children] if parameters else []
                    signature = qualified + "." + method_name + "(" + ",".join(parameter_types) + ")"
                    symbols.append({"kind": "method", "name": method_name, "qualified": signature,
                                    "line_start": method.start_point.row+1, "line_end": method.end_point.row+1,
                                    "metadata": {"class": qualified, "parameter_types": parameter_types}})
                    for mapping, fields in annotations(method).items():
                        verbs = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE", "PatchMapping": "PATCH"}
                        if not controller or mapping not in {*verbs, "RequestMapping"}:
                            continue
                        methods = [verbs[mapping]] if mapping in verbs else [v.rsplit(".", 1)[-1] for v in fields.get("method", ["ANY"])]
                        paths = fields.get("value", fields.get("path", [""]))
                        for base in bases:
                            for path in paths:
                                for verb in methods:
                                    endpoints.append({"method": verb, "path": "/" + "/".join(p.strip("/") for p in (base, path) if p.strip("/")),
                                                      "symbol": signature, "line": method.start_point.row+1})
            return
        for child in node.named_children:
            visit(child, parents)

    visit(tree.root_node)
    return {"symbols": symbols, "endpoints": endpoints,
            "warnings": ["Java parser reported incomplete syntax"] if tree.root_node.has_error else []}


def mapper_facts(text):
    # ElementTree does not retrieve external DTDs. Reject internal entities explicitly as well.
    if "<!ENTITY" in text.upper():
        raise ValueError("XML entity declarations are not supported")
    root = ET.fromstring(text)
    if root.tag != "mapper":
        return {"tables": [], "warnings": []}
    result = []
    fragments = {e.attrib["id"]: e for e in root.findall("sql") if "id" in e.attrib}

    def extract(element, seen=()):
        parts = [element.text or ""]
        for child in element:
            if child.tag == "include":
                key = child.attrib.get("refid", "")
                if key in fragments and key not in seen:
                    parts.append(extract(fragments[key], (*seen, key)))
            else:
                parts.append(extract(child, seen))
            parts.append(child.tail or "")
        return " ".join(parts)

    warnings = []
    for statement in root:
        if statement.tag not in {"select", "insert", "update", "delete"}:
            continue
        template = extract(statement)
        sql = re.sub(r"#\{[^}]+\}", "?", template)
        sql = re.sub(r"\$\{[^}]+\}", "__dynamic__", sql)
        try:
            import sqlglot
            from sqlglot import exp
            parsed = sqlglot.parse(sql, read="mysql")
            tables = sorted({table.name for node in parsed if node for table in node.find_all(exp.Table)
                             if table.name != "__dynamic__"})
        except Exception:
            warnings.append("Unresolved dynamic SQL: " + statement.attrib.get("id", ""))
            continue
        for table in tables:
            result.append({"table": table, "namespace": root.attrib.get("namespace", ""),
                           "statement": statement.attrib.get("id", ""), "operation": statement.tag,
                           "dynamic": any(e.tag in {"if", "choose", "foreach"} for e in statement.iter())})
    return {"tables": result, "warnings": warnings}
