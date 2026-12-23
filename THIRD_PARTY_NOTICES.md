# Third-party notices

## dsh-see-now

- Repository: <https://github.com/SAOS-3624/dsh-see-now>
- License: Apache License 2.0
- Local copies: `third_party/dsh-see-now/LICENSE`, `third_party/dsh-see-now/NOTICE`

`workbench/video_worker.py` contains an independent Python adaptation of two ideas from the project: low-resolution HSV frame-change scoring and combining change peaks with uniform frame coverage. The Node.js/DSH plugin itself is not installed or executed by O-Caml.

## dsh-realvoice

- Repository: <https://github.com/fourzkw/dsh-realvoice>
- License: MIT

The project was reviewed for architecture and memory strategy only. No source code is copied into O-Caml, and the plugin is not installed because its DSH GUI/workbench, TTS/audio-understanding stack, and default SenseVoice memory reservation do not fit the 2-core/1.75 GiB server.
