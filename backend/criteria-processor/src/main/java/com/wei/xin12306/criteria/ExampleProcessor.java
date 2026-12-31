package com.wei.xin12306.criteria;

import javax.annotation.processing.*;
import javax.lang.model.SourceVersion;
import javax.lang.model.element.Element;
import javax.lang.model.element.TypeElement;
import javax.lang.model.util.ElementFilter;
import javax.tools.Diagnostic;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;

/** 从实体的白名单列生成原包下的 *Example；生成阶段不访问数据库。 */
@SupportedAnnotationTypes("com.wei.xin12306.criteria.QueryColumn")
@SupportedSourceVersion(SourceVersion.RELEASE_17)
public final class ExampleProcessor extends AbstractProcessor {
    @Override
    public boolean process(Set<? extends TypeElement> annotations, RoundEnvironment round) {
        var models = new HashSet<TypeElement>();
        for (Element field : round.getElementsAnnotatedWith(QueryColumn.class)) {
            models.add((TypeElement) field.getEnclosingElement());
        }
        for (var model : models) {
            try {
                generate(model);
            } catch (IOException ex) {
                processingEnv.getMessager().printMessage(Diagnostic.Kind.ERROR, ex.toString(), model);
            }
        }
        return true;
    }

    private void generate(TypeElement model) throws IOException {
        var methods = new StringBuilder();
        var adapters = new HashSet<String>();
        for (var field : ElementFilter.fieldsIn(model.getEnclosedElements())) {
            QueryColumn column = field.getAnnotation(QueryColumn.class);
            if (column == null) continue;
            String jdbc = switch (column.jdbc()) {
                case DATE -> "Date";
                case TIME -> "Time";
                default -> "";
            };
            if (!jdbc.isEmpty() && adapters.add(jdbc)) {
                methods.append(template("Jdbc").replace("@Type@", jdbc)).append('\n');
            }
            String property = field.getSimpleName().toString();
            String type = field.asType().toString();
            var builder = new Column(methods, column.value(), property, type, jdbc);
            builder.add("IsNull", "is null", "", "");
            builder.add("EqualTo", "=", type + " value", "value");
            if (!column.equalityOrNullOnly()) builder.remaining();
        }
        String pkg = processingEnv.getElementUtils().getPackageOf(model).getQualifiedName().toString();
        String name = model.getSimpleName() + "Example";
        var file = processingEnv.getFiler().createSourceFile(pkg + "." + name, model);
        try (var writer = file.openWriter()) {
            writer.write(template("Example").replace("@Package@", pkg).replace("@Class@", name)
                    .replace("@Methods@", methods.toString().stripTrailing()));
        }
    }

    private static String template(String name) throws IOException {
        try (var in = ExampleProcessor.class.getResourceAsStream("/" + name + ".template")) {
            if (in == null) throw new IOException("Missing template: " + name);
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    private record Column(StringBuilder out, String sql, String property, String type, String jdbc) {
        void remaining() {
            add("IsNotNull", "is not null", "", "");
            String single = type + " value";
            add("NotEqualTo", "<>", single, "value");
            add("GreaterThan", ">", single, "value");
            add("GreaterThanOrEqualTo", ">=", single, "value");
            add("LessThan", "<", single, "value");
            add("LessThanOrEqualTo", "<=", single, "value");
            if (type.equals("java.lang.String")) {
                add("Like", "like", single, "value");
                add("NotLike", "not like", single, "value");
            }
            String list = "List<" + type + "> values";
            add("In", "in", list, "values");
            add("NotIn", "not in", list, "values");
            String pair = type + " value1, " + type + " value2";
            add("Between", "between", pair, "value1, value2");
            add("NotBetween", "not between", pair, "value1, value2");
        }

        void add(String suffix, String operator, String parameters, String args) {
            // 空值谓词没有参数；其余条件仍由 MyBatis 绑定值，不能把值拼入 SQL。
            String method = Character.toUpperCase(property.charAt(0)) + property.substring(1) + suffix;
            String adapter = jdbc.isEmpty() || args.isEmpty() ? "" : "ForJDBC" + jdbc;
            String values = args.isEmpty() ? "" : ", " + args + ", \"" + property + "\"";
            out.append("""
                            public Criteria and%s(%s) {
                                addCriterion%s("%s %s"%s);
                                return (Criteria) this;
                            }

                    """.formatted(method, parameters, adapter, sql, operator, values));
        }
    }
}
