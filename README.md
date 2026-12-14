# IWantToken — Website

[![Website](https://img.shields.io/badge/website-iwanttoken.online-blue)](https://iwanttoken.online)

**DeepSeek API gateway website / DeepSeek API 网关网站**

This repository contains the public-facing website for IWantToken, an OpenAI-compatible DeepSeek API gateway. It is not a standalone implementation of the gateway backend.

## Overview / 项目简介

- Developer onboarding and API documentation entry points
- Model pricing and usage information
- Account, API key and billing interface entry points

## Repository structure

| Path | Purpose |
| --- | --- |
| `index.html` | Main website entry point |
| `robots.txt` | Search crawler directives |
| `sitemap.xml` | Sitemap |
| `smbu/` | Separate study pages and third-party materials; check rights before redistribution |

## Local preview

From the repository root, run `python -m http.server 8000 --bind 127.0.0.1` and open `http://localhost:8000`. Backend-dependent functions may not work in a static preview.

## Local checks / 本地检查

Run `python .github/check_site.py` with Python 3.11+ to check both HTML entry points, the sitemap and crawler directives. See [CONTRIBUTING.md](CONTRIBUTING.md) for visual checks.

静态预览只验证页面展示，不会启动网关。请勿在本地预览中输入真实密钥或支付信息。

## Security

Never commit API keys, payment secrets, account data or private server configuration. See [SECURITY.md](SECURITY.md).

## Website

https://iwanttoken.online

Public source visibility does not itself grant an open-source license.
