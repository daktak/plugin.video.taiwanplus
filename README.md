# TaiwanPlus Kodi Video Plugin

A Kodi video plugin that lets users browse, search, and play videos from
[TaiwanPlus](https://www.taiwanplus.com/) (Taiwan Plus).

Based on the reverse-engineered behaviour of the official Android client
(`com.tw.taiwanplus`, TaiwanPlus v1.0.46).

## Features

- Browse TaiwanPlus VODs by category / program / season.
- Play VODs through the Brightcove playback API.
- Play the live channel.
- Keyword search (`POST /search`) plus popular searches (`GET /search/popular`).

## Backend endpoints used

- `GET  https://cmsapi.taiwanplus.com/category/{categoryType}`
- `GET  https://cmsapi.taiwanplus.com/category/{categoryId}/contents/page/{page}/size/{size}`
- `GET  https://cmsapi.taiwanplus.com/program/{programId}/vods/page/{page}/size/{size}`
- `GET  https://cmsapi.taiwanplus.com/program/{programId}/season/{seasonId}/vods/page/{page}/size/{size}`
- `POST https://cmsapi.taiwanplus.com/search`
- `GET  https://cmsapi.taiwanplus.com/live/bcvideoid`
- `GET  https://cmsapi.taiwanplus.com/vods/{vodId}/detail`
- `POST https://cmsapi.taiwanplus.com/auth/token`
- `GET  https://edge.api.brightcove.com/playback/v1/accounts/{accountId}/videos/{videoId}` (header `BCOV-POLICY: {policy}`)

## Installation

Copy this folder into the Kodi addons directory as
`~/.kodi/addons/plugin.video.taiwanplus/` (or install via a Kodi repository).
Requires `xbmc.python` and a player with `inputstream.adaptive` support
(Kodi >= 21.3 recommended).


## Auth (how the token is obtained)

The official app needs a token for content endpoints. The `hash` it sends to
`POST /auth/token` is **constructed on first run and can be persisted**:

```
hash = AES/GCM-NoPadding-encrypt(
    message   = "<deviceId>:com.tw.taiwanplus",
    key       = b"hbHng5BdV9urtepKZPMynFrBVt98NkCk",   # UTF-8 AES-256 key
    iv/nonce  = b"4bue3paq7Ukg",                        # UTF-8, 12 bytes
    tagLength = 128,                                    # GCM tag appended to ciphertext
    output    = Base64 (Android Base64.DEFAULT, trailing \n)
)
```

* `deviceId` — in the official app this is `Settings.Secure.ANDROID_ID`. The
  plugin generates a stable random id once and saves it as the `device_id`
  addon setting.
* `POST /auth/token` (form field `hash`) -> `{success, code, message, data}`;
  `data` is the access token, sent afterwards as the `Token` header. It is
  cached in memory; you can also pre-seed `access_token`.
* `auth_hash` setting — optional explicit `hash` (e.g. captured from the
  official app) that overrides auto-generation.
* The `User-Agent` must use the official client format, e.g.
  `TaiwanPlus/1.0.46 (Android/14; ...; Release)`. A browser user agent is
  rejected with `9801 Invalid client auth hash content`.
* Requires the Kodi `script.module.pycryptodome` module for AES-GCM.

## Subtitles

Subtitle tracks are preserved and exposed through Kodi `inputstream.adaptive`
instead of collapsing playback to one subtitle. The plugin keeps the original
HLS master playlist, collects HLS `EXT-X-MEDIA:TYPE=SUBTITLES`, Brightcove
`text_tracks`, and external subtitle URLs, and passes external URLs to
`ListItem.setSubtitles()`. Use Kodi's normal subtitle selection during playback.
`preferred_resolution` filters video renditions only; it does not remove
subtitle groups.

## Video quality

The addon has a `preferred_resolution` setting:

- `auto` (default): pass the Brightcove HLS master playlist to Kodi and let
  `inputstream.adaptive` choose renditions. When `inputstream.adaptive` is not
  available (direct playback), the highest-quality rendition is selected instead.
- `360p`, `540p`, `720p`, `1080p`: choose the highest-bandwidth HLS rendition
  not exceeding that height; falls back to the lowest available rendition or the
  master playlist.
- `max`: choose the highest-resolution/highest-bandwidth HLS rendition.

This is a preference, not a guarantee; not every VOD has every resolution.

## Notes

- The plugin targets the Kodi 21.3+ Python video plugin API (`IResolveURL`).
- Playback resolves an HLS stream from the Brightcove video id returned by the
  content API.
- Content API calls are authenticated with a token obtained via
  `POST /auth/token` using the AES-GCM auth hash described above.
