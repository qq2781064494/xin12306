"""模型只由进程配置选择；客户端请求无权改动命令、地址或模型。"""

from .providers import ModelClient, evaluation_client


def from_config(get):
    provider = get("agent.model.provider", "off")
    if provider == "off":
        return None
    return ModelClient(provider, get("agent.model.name", ""), timeout=get("agent.model.timeout-seconds", 60))


def flags(parser):
    parser.add_argument("--provider", choices=["off", "codex"], default="off")
    parser.add_argument("--model", default="")
    parser.add_argument("--timeout", type=int, default=90)


def local_client(args):
    return evaluation_client(args.model, args.timeout) if args.provider == "codex" else None


def model_info(client):
    return {"enabled": client is not None, "provider": client.provider if client else "off",
            "name": client.model if client else ""}
