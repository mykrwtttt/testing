# RedNote translation via GitHub Actions

The `Translate RedNote video` workflow uses the Chinese transcription and Google
translation functions from [Hadi990op/rednote-translate](https://github.com/Hadi990op/rednote-translate)
at commit `b88430051e4dce19392138228bd4727a8aa92ffb`. The downloader is
XHS-Downloader at `3199e336c4ee012c3596ac4a15f2279cec7f870c`, called by
`tools/xhs_prefetch.py` to support very large videos. No translation or speech
API key is needed, but the workflow depends on RedNote, Google Translate and
Hugging Face being reachable from GitHub's runners.

Run the workflow on this branch with a RedNote URL and its `xsec_token`. It
assumes Chinese speech and translates to English. Its artifact contains an MP4
with a **selectable English subtitle track** (original audio is retained), a
separate English SRT, Chinese transcript and SRT, and timestamped English
segments. Select subtitles in your player if they do not appear automatically;
this does not translate text already burned into the picture. This is not a dub.

Artifacts are kept for 7 days. A failure or timeout may leave partial transcripts
in the artifact but must not be treated as a completed translation. Long videos,
rate limits, expired RedNote tokens and GitHub's six-hour job limit may prevent
completion. Optional RedNote cookies may be supplied using the workflow's
base64-encoded Netscape cookies input or `XHS_COOKIES_B64` repository secret.
