# Third-party notices

## XiaoZhi protocol references

`docs/reference/xiaozhi-websocket.md`, `docs/reference/xiaozhi-mcp-protocol.md`
and `docs/reference/xiaozhi-mcp-usage.md` are copies of `docs/websocket.md`,
`docs/mcp-protocol.md` and `docs/mcp-usage.md` from
[78/xiaozhi-esp32](https://github.com/78/xiaozhi-esp32), kept here as the
protocol the gateway implements.

```
MIT License

Copyright (c) 2025 Shenzhen Xinzhi Future Technology Co., Ltd.
Copyright (c) 2025 Project Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Installed at build or run time, not included in this repository

The Docker image installs Python packages from PyPI (see
`gateway/pyproject.toml`), including `piper-tts`, and Piper voice models are
downloaded on first use. Each comes under its own license.
