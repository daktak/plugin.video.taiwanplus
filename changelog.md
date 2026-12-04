# Changelog

## 1.1.0

- Update target to Kodi Omega 21.3+ (`xbmc.python` 3.0.1).
- Require `inputstream.adaptive`.
- Use `ListItem.setIsPlayable`, `ListItem.setMimeType`, `ListItem.setContentLookup`, and `inputstream.adaptive`.
- Prefer `InfoTagVideo` over deprecated `ListItem.setInfo`, with fallback.
- Keep classic `xbmcpython.pluginsource` + `xbmcplugin.setResolvedUrl` API.

## 1.0.1

- Addon.xml extension point changed to `xbmc.addon.video` for video addon recognition.
- Added `resources/settings.xml` with `auth_hash` and `access_token` settings; the plugin
  authenticates with `POST /auth/token` and sends a `Token` header on content requests.
- Browse: live channel, program/news categories, category/program/season VOD listings.
- Search: popular searches and keyword search.
- Play: VOD playback via Brightcove, live channel playback.
- Kodi >= 21.3 video plugin API (`IResolveURL`, `inputstream.adaptive`).

## 1.0.0

- Initial release.
