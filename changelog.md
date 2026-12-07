# Changelog

## Unreleased

- Direct playback (no `inputstream.adaptive`) now selects an HLS rendition playlist
  instead of the master playlist, which Kodi's built-in HLS demuxer can stall on.
- HLS subtitle playlist URLs are no longer passed to `ListItem.setSubtitles()`; they
  are not subtitle files and blocked playback.
- Remote subtitles are downloaded and cached locally before being handed to Kodi.
- Added timing/diagnostic logging around playback resolution and HTTP requests.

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
