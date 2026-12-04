# Windows `uvicorn --reload` 下大音频上传 OSS 触发 `AssertionError: Data should not be empty`

## 现象

- 在 Windows（CPython 3.12.14）使用 `uvicorn --reload` 启动后端并对较大音视频文件（例如抽轨后约 5.67MB 的 MP3）发起阿里云百炼临时 OSS 上传时，任务长期停留在 `running`（进度 `25%`）。
- 控制台高频刷屏抛出：
  - `File "...\Lib\asyncio\selector_events.py", line 1137, in _write_send`
  - `assert self._buffer, 'Data should not be empty'`
  - `AssertionError: Data should not be empty`
- 中断进程时伴随 `OSError: [WinError 10038] 在一个非套接字上尝试了一个操作`。

## 根因

1. `uvicorn --reload` 在 Windows 上会使用 `asyncio.windows_events._WindowsSelectorEventLoop`（而非 `ProactorEventLoop`）。
2. CPython 3.12.14 `Lib\asyncio\selector_events.py` 第 1136–1147 行的 `_SelectorSocketTransport._write_send()` 在调用 `self._sock.send(buffer)` 之前先执行了 `buffer = self._buffer.popleft()`；当大文件上传触发底层发送缓冲区满（`BlockingIOError`）时未将 `buffer` 放回队列，导致后续写就绪回调命中 `assert self._buffer, 'Data should not be empty'` 并陷入回调死循环。

## 解决方法

- 在 [asr.py](file:///d:/Codes/Projects/Portfolio-Project/MEET/backend/app/providers/asr.py) 中新增 `_upload_to_oss_sync`，在真实网络请求分支（`self._client is None`）下通过 `await asyncio.to_thread(_upload_to_oss_sync, ...)` 使用同步 `httpx.Client(trust_env=False)` 完成 OSS 表单直传，彻底绕开 `SelectorEventLoop._write_send()`，同时不阻塞事件循环。
- 单元测试注入 `MockTransport`（`self._client is not None`）时仍走异步 `client.post(...)`，保持测试零外网隔离。
