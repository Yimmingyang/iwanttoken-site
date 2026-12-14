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
| `smbu/` | Additional site content |

## Local preview

From the repository root, run `python -m http.server 8000` and open `http://localhost:8000`. Backend-dependent functions may not work in a static preview.

## Security

Never commit API keys, payment secrets, account data or private server configuration. See [SECURITY.md](SECURITY.md).

## Website

https://iwanttoken.online

Public source visibility does not itself grant an open-source license.
