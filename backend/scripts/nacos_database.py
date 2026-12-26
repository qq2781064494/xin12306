"""Maintenance scripts resolve their database from the same service configuration."""

from urllib.parse import urlsplit
from xin_config import load


def database_settings(service):
    snapshot = load(service)
    endpoint = urlsplit(snapshot.get("spring.datasource.url").removeprefix("jdbc:"))
    return {"host": endpoint.hostname, "port": endpoint.port or 3306,
            "user": snapshot.get("spring.datasource.username"),
            "password": snapshot.get("spring.datasource.password"),
            "database": endpoint.path.lstrip("/")}


def configure_arguments(args, service="business"):
    """Preserve explicit operation arguments; unset deployment values come from Nacos."""
    settings = database_settings(service)
    for key, value in settings.items():
        if hasattr(args, key) and getattr(args, key) is None:
            setattr(args, key, value)
    return settings
