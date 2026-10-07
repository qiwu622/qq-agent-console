# Third-party code

`reference/astrbot_plugin_hapi_connector` contains the deployed integration fork of
https://github.com/LiJinHao999/astrbot_plugin_hapi_connector, authored by LiJinHao999.
Its AGPL-3.0 license is retained in that directory. Modified session, permission,
attachment and notification code is included for reproducible integration tests.

QQ Tools is an external AstrBot plugin:
https://github.com/YUMU1658/astrbot_plugin_qq_tools . It is not vendored here.
Install it separately to enable its registered QQ platform tools.

Claude Code and DeepSeek Harness are installed dependencies, not copied binaries.
DSH adapter targets @deepseek-ai/dsh 0.1.0-rc.8.
See each dependency's own license. This private snapshot does not grant a new
license to unpublished first-party code or change any upstream license.

OpenCode proxy deployment downloads the pinned v46 release of
https://github.com/zkygwxf-bot/opencode-proxy (MIT).
The license is retained in deploy/opencode-proxy/LICENSE.opencode-proxy.
Upstream runtime code and session identities are not committed to this repository.
