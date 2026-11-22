# Glass voice surface source

This directory is a non-commercial study adaptation of:

- https://github.com/zq52xy/glass-voice-orb-study

The upstream project is source-available under a non-commercial study license,
not an OSI open-source license. Its `LICENSE.txt` and `NOTICE.md` are kept in
this directory and apply to the adapted files.

## Local changes

- ES module packaging for the Vue application.
- WebGL2 renderer adapted for an embedded, centered stage.
- Larger expanded surface for live transcript, chart, and experiment state.
- Dialog state separated from voice state so the surface can stay open while
  the assistant is idle, listening, thinking, or speaking.
- Original procedural backdrop generated at runtime.
- Upstream background photographs are not copied or used.

This adaptation must remain non-commercial and must retain the upstream
license, notice, attribution, and non-commercial restrictions.
