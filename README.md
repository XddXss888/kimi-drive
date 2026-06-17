# Kimi Drive

基于 Kimi K2.6 代码执行能力的 Web 云盘，利用 Kimi 沙箱的持久化目录 `/mnt/agents/.user/auth` 作为存储后端。

## 在线体验

**[https://chenloong999-kimi-drive.hf.space](https://chenloong999-kimi-drive.hf.space)**

## 功能

- 浏览文件/文件夹（首次从 Kimi 加载，后续缓存秒开）
- 上传文件（限 100KB，受 Kimi 消息长度限制）
- 下载文件
- 删除文件/文件夹
- 新建文件夹
- 文本文件在线编辑并保存（支持 txt/md/py/json/yaml 等）
- 图片在线预览（支持 png/jpg/gif/webp 等）
- Token 前端配置，连接状态实时显示
- 所有操作带状态栏反馈
- 移动端适配

## 技术原理

```
浏览器 → Flask API → Kimi K2.6 Chat API (Connect 协议) → 沙箱执行 Python → 操作 /mnt/agents/.user/auth
```

1. 用户操作被转换为 Python 代码
2. 通过 Kimi 的 Connect (gRPC-Web) 协议发送给 K2.6 模型
3. Kimi 在沙箱中执行代码并返回结果
4. Flask 解析结果返回给前端

### 关键技术

- **Connect 协议**：请求体用帧格式 `[0x00][4字节大端长度][JSON]` 包装
- **文件树缓存**：首次调用 Kimi 扫描完整目录树缓存在内存，后续列表 <300ms
- **互斥锁**：Kimi 免费账号不允许并发对话，所有 API 调用串行执行
- **Base64 传输**：文件通过 base64 编码嵌入 Python 代码中传递

### API 端点

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/config` | GET/POST | 获取/设置 Token |
| `/api/list?path=` | GET | 列出目录（带缓存） |
| `/api/upload` | POST | 上传文件（multipart） |
| `/api/download?path=` | GET | 下载文件 |
| `/api/delete` | POST | 删除文件/文件夹 |
| `/api/mkdir` | POST | 新建文件夹 |
| `/api/preview?path=` | GET | 预览文件（文本/图片） |
| `/api/save` | POST | 保存编辑后的文本 |

## 部署

### HuggingFace Spaces (Docker)

项目已配置 `Dockerfile`，直接推送到 HF Space 即可：

```bash
# 创建 Space (选 Docker SDK, cpu-basic)
# 上传 app.py, requirements.txt, Dockerfile
```

### 本地运行

```bash
pip install flask requests gunicorn
python app.py
# 访问 http://localhost:7860
```

## 使用方法

1. 打开网页，点击右上角 ⚙ 设置
2. 登录 [kimi.com](https://www.kimi.com)，F12 打开 DevTools → Network
3. 随便发一条消息，找到 `ChatService/Chat` 请求
4. 复制 `authorization` header 的值，粘贴到设置中
5. 点击「连接」，显示「已连接」后即可使用

## 限制

- 单文件上传限制 100KB（base64 编码后嵌入 Kimi 消息，受消息长度限制）
- Token 会过期（约 30 天），过期后需重新获取
- 免费账号有调用频率限制，操作间需间隔几秒
- Kimi 沙箱存储空间未知，不建议存大量文件

## 文件结构

```
├── app.py              # Flask 应用（后端 + 前端 HTML）
├── Dockerfile          # HF Spaces Docker 配置
├── requirements.txt    # Python 依赖
└── README.md
```

## License

MIT
