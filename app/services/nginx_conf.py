"""Nginx server-block templates."""
from __future__ import annotations

import re

SITES_AVAILABLE = "/etc/nginx/sites-available"
SITES_ENABLED = "/etc/nginx/sites-enabled"

SITE_TYPES = ["Static Website", "Single-Page App (React)", "Reverse Proxy – Node.js",
              "Reverse Proxy – Django", "Reverse Proxy – Flask"]

_DOMAIN_RE = re.compile(r"^(_|[A-Za-z0-9]([A-Za-z0-9\-\.\*]*[A-Za-z0-9])?)$")


def valid_domain(domain: str) -> bool:
    return bool(_DOMAIN_RE.match(domain.strip()))


def site_filename(domain: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", domain.strip()) or "default-site"


def _server_names(domain: str) -> str:
    d = domain.strip() or "_"
    if d != "_" and not d.startswith("www.") and d.count(".") == 1:
        return f"{d} www.{d}"
    return d


def static_block(domain: str, root: str, spa: bool = False) -> str:
    fallback = "/index.html" if spa else "=404"
    return f"""server {{
    listen 80;
    listen [::]:80;
    server_name {_server_names(domain)};

    root {root};
    index index.html index.htm;

    location / {{
        try_files $uri $uri/ {fallback};
    }}

    location ~* \\.(?:css|js|jpg|jpeg|png|gif|ico|svg|woff2?)$ {{
        expires 7d;
        add_header Cache-Control "public";
        access_log off;
    }}

    gzip on;
    gzip_types text/plain text/css application/json application/javascript image/svg+xml;
}}
"""


def proxy_block(domain: str, port: int, static_alias: tuple[str, str] | None = None) -> str:
    extra = ""
    if static_alias:
        url, path = static_alias
        extra = f"""
    location {url} {{
        alias {path};
        expires 7d;
    }}
"""
    return f"""server {{
    listen 80;
    listen [::]:80;
    server_name {_server_names(domain)};

    client_max_body_size 50M;
{extra}
    location / {{
        proxy_pass http://127.0.0.1:{port};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 90;
    }}
}}
"""


def render(site_type: str, domain: str, root: str = "", port: int = 3000) -> str:
    if site_type == "Static Website":
        return static_block(domain, root)
    if site_type.startswith("Single-Page"):
        return static_block(domain, root, spa=True)
    return proxy_block(domain, port)
