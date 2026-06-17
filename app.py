"""
Kimi Drive - 基于 Kimi K2.6 代码执行的 Web 文件管理器
方案1: 文件树缓存 + 预览/编辑 + 状态反馈
"""

import struct, json, base64, os, re, time, threading
from flask import Flask, request, jsonify, send_file
from io import BytesIO
import requests as http_requests

app = Flask(__name__)

API_URL = "https://www.kimi.com/apiv2/kimi.gateway.chat.v1.ChatService/Chat"
BASE_DIR = "/mnt/agents/.user/auth"
CONFIG_FILE = "/tmp/kimi_drive_config.json"

# ─── 文件树缓存 ───
file_cache = {"tree": None, "time": 0, "loading": False}
cache_lock = threading.Lock()
kimi_lock = threading.Lock()  # 防止并发调用 Kimi


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)
    return {}


def save_config(cfg):
    with open(CONFIG_FILE, "w") as f:
        json.dump(cfg, f)


def kimi_exec(code: str) -> str:
    cfg = load_config()
    token = cfg.get("token", "")
    if not token:
        return "ERROR:NO_TOKEN"

    with kimi_lock:  # 串行执行，避免并发限制
        prompt = f"请执行以下Python代码，只输出代码的运行结果，不要额外解释：\n```python\n{code}\n```"
        payload = json.dumps({
            "scenario": "SCENARIO_K2D5",
            "tools": [{"type": "TOOL_TYPE_SEARCH", "search": {}}],
            "message": {
                "role": "user",
                "blocks": [{"message_id": "", "text": {"content": prompt}}],
                "scenario": "SCENARIO_K2D5",
            },
            "options": {"thinking": False, "enable_plugin": False},
        }, ensure_ascii=False).encode("utf-8")

        body = struct.pack(">BI", 0, len(payload)) + payload
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/connect+json",
            "connect-protocol-version": "1",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Origin": "https://www.kimi.com",
            "Referer": "https://www.kimi.com/",
            "x-msh-platform": "web",
            "x-msh-device-id": cfg.get("device_id", "7652319742107060747"),
            "x-msh-session-id": cfg.get("session_id", "1731583479191625437"),
            "x-traffic-id": cfg.get("user_id", ""),
            "r-timezone": "Asia/Shanghai",
            "x-language": "zh-CN",
        }

        try:
            resp = http_requests.post(API_URL, headers=headers, data=body, timeout=120)
        except Exception as e:
            return f"ERROR:{e}"

        if resp.status_code != 200:
            return f"ERROR:HTTP_{resp.status_code}"

        data = resp.content
        i = 0
        tool_contents = ""
        text_content = ""

        while i < len(data):
            if i + 5 > len(data):
                break
            length = struct.unpack(">I", data[i + 1:i + 5])[0]
            frame_data = data[i + 5:i + 5 + length]
            i += 5 + length
            try:
                obj = json.loads(frame_data)
                block = obj.get("block", {})
                op = obj.get("op", "")
                if "tool" in block:
                    tool = block["tool"]
                    if "contents" in tool:
                        c = tool["contents"]
                        if isinstance(c, list):
                            for item in c:
                                if isinstance(item, dict) and "text" in item:
                                    tool_contents += item["text"]
                                elif isinstance(item, str):
                                    tool_contents += item
                        elif isinstance(c, str):
                            tool_contents += c
                if "text" in block:
                    content = block["text"].get("content", "")
                    if op in ("append", "set") and content:
                        text_content += content
                if "error" in obj:
                    err = obj["error"]
                    code_str = err.get("code", "")
                    if "unauthenticated" in code_str or "INVALID_AUTH_TOKEN" in str(err):
                        return "ERROR:TOKEN_INVALID"
                    return f"ERROR:{json.dumps(err, ensure_ascii=False)}"
            except (json.JSONDecodeError, UnicodeDecodeError):
                pass

        return tool_contents or text_content


# ─── 缓存相关 ───
def refresh_cache():
    """调用 Kimi 获取完整文件树并缓存"""
    code = """
import os, json, time

def scan(path):
    result = []
    if not os.path.isdir(path):
        return result
    for name in sorted(os.listdir(path)):
        fp = os.path.join(path, name)
        try:
            stat = os.stat(fp)
            entry = {"name": name, "is_dir": os.path.isdir(fp), "size": stat.st_size,
                     "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))}
            if entry["is_dir"]:
                entry["children"] = scan(fp)
            result.append(entry)
        except:
            pass
    return result

tree = scan("/mnt/agents/.user/auth")
print(json.dumps(tree))
"""
    output = kimi_exec(code)
    if output.startswith("ERROR:"):
        return output

    try:
        match = re.search(r'\[.*\]', output, re.DOTALL)
        if match:
            tree = json.loads(match.group())
            with cache_lock:
                file_cache["tree"] = tree
                file_cache["time"] = time.time()
                file_cache["loading"] = False
            return None
    except (json.JSONDecodeError, AttributeError):
        pass
    return f"ERROR:PARSE_FAIL:{output[:200]}"


def get_subtree(path):
    """从缓存中获取子目录内容"""
    tree = file_cache.get("tree")
    if tree is None:
        return None
    if not path:
        return tree
    parts = path.strip("/").split("/")
    current = tree
    for part in parts:
        found = None
        for item in current:
            if item["name"] == part and item["is_dir"]:
                found = item.get("children", [])
                break
        if found is None:
            return None
        current = found
    return current


def invalidate_cache():
    with cache_lock:
        file_cache["tree"] = None
        file_cache["time"] = 0


# ─── Routes ───
@app.route("/")
def index():
    return INDEX_HTML


@app.route("/api/config", methods=["GET"])
def api_get_config():
    cfg = load_config()
    return jsonify({"has_token": bool(cfg.get("token")), "user_id": cfg.get("user_id", "")})


@app.route("/api/config", methods=["POST"])
def api_set_config():
    data = request.json
    cfg = load_config()
    if "token" in data:
        token = data["token"].strip().removeprefix("Bearer").strip()
        cfg["token"] = token
        try:
            payload_b64 = token.split(".")[1]
            payload_b64 += "=" * (4 - len(payload_b64) % 4)
            jwt_data = json.loads(base64.b64decode(payload_b64))
            cfg["user_id"] = jwt_data.get("sub", "")
            cfg["device_id"] = jwt_data.get("device_id", "7652319742107060747")
            cfg["session_id"] = jwt_data.get("ssid", "")
        except Exception:
            pass
        save_config(cfg)
        invalidate_cache()
        # 验证 token：尝试列文件
        output = kimi_exec('import os; print("OK" if os.path.isdir("/mnt/agents/.user/auth") else "FAIL")')
        if "OK" in output:
            # 顺便刷新缓存
            # 缓存已失效，下次list时再刷新
            return jsonify({"success": True, "connected": True})
        elif "TOKEN_INVALID" in output:
            return jsonify({"success": False, "error": "Token 无效或已过期"})
        else:
            return jsonify({"success": False, "error": output})
    return jsonify({"success": False, "error": "no token"})


@app.route("/api/list")
def api_list():
    subdir = request.args.get("path", "")
    # 检查缓存
    with cache_lock:
        has_cache = file_cache["tree"] is not None
        is_loading = file_cache["loading"]

    if not has_cache and not is_loading:
        with cache_lock:
            file_cache["loading"] = True
        err = refresh_cache()
        if err:
            return jsonify({"error": err, "files": []})

    if not has_cache and is_loading:
        return jsonify({"error": "正在加载文件列表...", "files": [], "loading": True})

    subtree = get_subtree(subdir)
    if subtree is None:
        return jsonify({"error": "目录不存在", "files": []})

    files = []
    for item in subtree:
        files.append({
            "name": item["name"],
            "is_dir": item["is_dir"],
            "size": item["size"],
            "mtime": item["mtime"],
        })
    return jsonify({"files": files, "cached": True, "cache_age": int(time.time() - file_cache["time"])})


@app.route("/api/upload", methods=["POST"])
def api_upload():
    file = request.files.get("file")
    subdir = request.form.get("path", "")
    if not file:
        return jsonify({"error": "no file"}), 400

    file_data = file.read()
    if len(file_data) > 100 * 1024:  # 100KB 限制
        return jsonify({"success": False, "error": "文件过大，限制 100KB（Kimi 消息长度限制）"}), 400

    content_b64 = base64.b64encode(file_data).decode()
    filename = file.filename.replace('"', '\\"').replace("'", "\\'")
    target = BASE_DIR if not subdir else f"{BASE_DIR}/{subdir}"

    code = f"""
import base64, os
target_dir = "{target}"
os.makedirs(target_dir, exist_ok=True)
filepath = os.path.join(target_dir, "{filename}")
data = base64.b64decode("{content_b64}")
with open(filepath, "wb") as f:
    f.write(data)
print(f"OK:{{len(data)}}")
"""
    output = kimi_exec(code)
    invalidate_cache()
    # 缓存已失效，下次list时再刷新
    if "OK:" in output:
        return jsonify({"success": True, "size": output.split("OK:")[1].strip()})
    return jsonify({"success": False, "error": output})


@app.route("/api/download")
def api_download():
    filepath = request.args.get("path", "")
    if not filepath:
        return jsonify({"error": "no path"}), 400

    full_path = f"{BASE_DIR}/{filepath}"
    code = f"""
import base64
with open("{full_path}", "rb") as f:
    data = f.read()
print(base64.b64encode(data).decode())
"""
    output = kimi_exec(code)
    output = output.strip()
    lines = output.split("\n")
    b64_data = ""
    for line in lines:
        line = line.strip()
        if re.match(r'^[A-Za-z0-9+/=]+$', line) and len(line) > 10:
            b64_data += line

    if not b64_data:
        return jsonify({"error": "读取失败", "raw": output[:200]}), 500

    try:
        file_bytes = base64.b64decode(b64_data)
        filename = filepath.split("/")[-1]
        return send_file(BytesIO(file_bytes), as_attachment=True, download_name=filename)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/preview")
def api_preview():
    """预览文件：文本返回内容，图片返回 base64 data URL"""
    filepath = request.args.get("path", "")
    if not filepath:
        return jsonify({"error": "no path"}), 400

    filename = filepath.split("/")[-1].lower()
    ext = filename.rsplit(".", 1)[-1] if "." in filename else ""

    img_exts = {"png", "jpg", "jpeg", "gif", "bmp", "webp", "svg", "ico"}
    text_exts = {"txt", "md", "py", "js", "ts", "json", "yaml", "yml", "toml",
                 "xml", "html", "css", "sh", "bash", "conf", "cfg", "ini", "log",
                 "csv", "env", "gitignore", "dockerfile", "makefile", "rst"}

    is_image = ext in img_exts
    is_text = ext in text_exts or not ext  # 无扩展名默认当文本

    full_path = f"{BASE_DIR}/{filepath}"
    code = f"""
import base64
with open("{full_path}", "rb") as f:
    data = f.read()
print(base64.b64encode(data).decode())
"""
    output = kimi_exec(code)
    output = output.strip()
    lines = output.split("\n")
    b64_data = ""
    for line in lines:
        line = line.strip()
        if re.match(r'^[A-Za-z0-9+/=]+$', line) and len(line) > 10:
            b64_data += line

    if not b64_data:
        return jsonify({"error": "读取失败"}), 500

    try:
        file_bytes = base64.b64decode(b64_data)
    except Exception:
        return jsonify({"error": "解码失败"}), 500

    if is_image:
        mime_map = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                    "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp",
                    "svg": "image/svg+xml", "ico": "image/x-icon"}
        mime = mime_map.get(ext, "image/png")
        data_url = f"data:{mime};base64,{base64.b64encode(file_bytes).decode()}"
        return jsonify({"type": "image", "data": data_url, "name": filepath.split("/")[-1]})

    if is_text:
        try:
            text = file_bytes.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = file_bytes.decode("gbk")
            except UnicodeDecodeError:
                return jsonify({"type": "binary", "size": len(file_bytes)})
        return jsonify({"type": "text", "content": text, "name": filepath.split("/")[-1]})

    return jsonify({"type": "binary", "size": len(file_bytes)})


@app.route("/api/save", methods=["POST"])
def api_save():
    """保存编辑后的文本文件"""
    data = request.json
    filepath = data.get("path", "")
    content = data.get("content", "")
    if not filepath:
        return jsonify({"error": "no path"}), 400

    content_b64 = base64.b64encode(content.encode("utf-8")).decode()
    full_path = f"{BASE_DIR}/{filepath}"
    code = f"""
import base64
data = base64.b64decode("{content_b64}")
with open("{full_path}", "wb") as f:
    f.write(data)
print(f"OK:{{len(data)}}")
"""
    output = kimi_exec(code)
    invalidate_cache()
    # 缓存已失效，下次list时再刷新
    if "OK:" in output:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": output})


@app.route("/api/delete", methods=["POST"])
def api_delete():
    filepath = request.json.get("path", "")
    if not filepath:
        return jsonify({"error": "no path"}), 400

    full_path = f"{BASE_DIR}/{filepath}"
    code = f"""
import os, shutil
path = "{full_path}"
if os.path.isdir(path):
    shutil.rmtree(path)
    print("OK:dir")
elif os.path.isfile(path):
    os.remove(path)
    print("OK:file")
else:
    print("ERROR:not_found")
"""
    output = kimi_exec(code)
    invalidate_cache()
    # 缓存已失效，下次list时再刷新
    if "OK:" in output:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": output})


@app.route("/api/mkdir", methods=["POST"])
def api_mkdir():
    dirname = request.json.get("path", "")
    if not dirname:
        return jsonify({"error": "no path"}), 400

    full_path = f"{BASE_DIR}/{dirname}"
    code = f"""
import os
os.makedirs("{full_path}", exist_ok=True)
print("OK")
"""
    output = kimi_exec(code)
    invalidate_cache()
    # 缓存已失效，下次list时再刷新
    if "OK" in output:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": output})


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>Kimi Drive</title>
<style>
:root { --pri: #5b6abf; --pri-d: #4a58a0; --bg: #f5f6fa; --card: #fff; --bdr: #ebedf0; --txt: #1a1a2e; --txt2: #8c8c9a; --red: #e25555; --grn: #2eab6a; --org: #e89b2d; --r: 10px; }
*{margin:0;padding:0;box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",sans-serif;background:var(--bg);min-height:100vh;min-height:100dvh;color:var(--txt)}
.container{max-width:680px;margin:0 auto;padding:16px}

.header{background:linear-gradient(135deg,#5b6abf,#7c5cbf);color:#fff;padding:16px 20px;border-radius:var(--r);margin-bottom:12px;display:flex;align-items:center;justify-content:space-between}
.header h1{font-size:18px;font-weight:700}
.header p{opacity:.8;font-size:11px;margin-top:2px}
.hdr-right{display:flex;align-items:center;gap:8px}
.conn-badge{font-size:11px;padding:3px 8px;border-radius:20px;white-space:nowrap}
.conn-badge.on{background:rgba(46,171,106,.25);color:#2eab6a}
.conn-badge.off{background:rgba(226,85,85,.25);color:#e25555}
.settings-btn{background:rgba(255,255,255,.2);border:none;color:#fff;width:34px;height:34px;border-radius:50%;font-size:16px;cursor:pointer;display:flex;align-items:center;justify-content:center}

/* Status Bar */
.status-bar{display:none;align-items:center;gap:8px;padding:10px 14px;border-radius:var(--r);margin-bottom:12px;font-size:13px;animation:fadeIn .3s}
.status-bar.show{display:flex}
.status-bar.info{background:#eef0ff;color:var(--pri)}
.status-bar.success{background:#e8f8ef;color:var(--grn)}
.status-bar.error{background:#fdeaea;color:var(--red)}
.status-bar.loading{background:#fff8ea;color:var(--org)}
.status-spinner{width:14px;height:14px;border:2px solid currentColor;border-top-color:transparent;border-radius:50%;animation:spin .7s linear infinite;flex-shrink:0}
.status-bar .status-text{flex:1}
.status-bar .status-close{background:none;border:none;color:inherit;cursor:pointer;font-size:16px;opacity:.6;padding:0 4px}
@keyframes fadeIn{from{opacity:0;transform:translateY(-4px)}to{opacity:1;transform:translateY(0)}}
@keyframes spin{to{transform:rotate(360deg)}}

.modal-overlay{display:none;position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:1000;align-items:center;justify-content:center;padding:16px}
.modal-overlay.show{display:flex}
.modal{background:var(--card);border-radius:14px;padding:20px;width:100%;max-width:500px;max-height:85vh;overflow-y:auto}
.modal h2{font-size:17px;margin-bottom:12px}
.modal label{font-size:12px;color:var(--txt2);display:block;margin-bottom:4px;margin-top:10px}
.modal textarea,.modal input[type=text]{width:100%;padding:10px 12px;border:1px solid var(--bdr);border-radius:8px;font-size:13px;font-family:monospace;resize:vertical}
.modal textarea{min-height:70px}
.modal .btn-row{display:flex;gap:8px;margin-top:16px}
.modal .btn-row button{flex:1;padding:10px;border:none;border-radius:8px;font-size:14px;font-weight:500;cursor:pointer}
.btn-save{background:var(--pri);color:#fff}
.btn-cancel{background:var(--bg);color:var(--txt)}

/* Preview Modal */
.preview-modal .modal{max-width:640px}
.preview-img{max-width:100%;max-height:60vh;border-radius:8px;display:block;margin:0 auto}
.preview-editor{width:100%;min-height:300px;max-height:55vh;padding:12px;border:1px solid var(--bdr);border-radius:8px;font-family:"SF Mono",Monaco,Menlo,monospace;font-size:13px;line-height:1.6;resize:vertical;tab-size:4}
.preview-title{font-size:14px;font-weight:600;margin-bottom:10px;word-break:break-all}
.preview-bar{display:flex;gap:8px;margin-top:12px;justify-content:flex-end}
.preview-bar button{padding:8px 16px;border:none;border-radius:8px;font-size:13px;cursor:pointer}

.toolbar{display:flex;gap:8px;margin-bottom:12px;overflow-x:auto;padding-bottom:2px}
.toolbar button{padding:8px 14px;border:none;border-radius:8px;cursor:pointer;font-size:13px;font-weight:500;white-space:nowrap;transition:all .15s}
.btn-primary{background:var(--pri);color:#fff}
.btn-primary:active{background:var(--pri-d);transform:scale(.96)}
.btn-secondary{background:var(--card);color:var(--txt);border:1px solid var(--bdr)!important}

.breadcrumb{font-size:13px;color:var(--txt2);padding:4px 0 10px;overflow-x:auto;white-space:nowrap}
.breadcrumb a{color:var(--pri);text-decoration:none;cursor:pointer;padding:2px 0}

.file-list{background:var(--card);border-radius:var(--r);overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.04)}
.file-item{display:flex;align-items:center;padding:12px 14px;border-bottom:1px solid var(--bdr);transition:background .1s;cursor:pointer}
.file-item:active{background:#f0f1ff}
.file-item:last-child{border-bottom:none}
.file-icon{width:36px;height:36px;display:flex;align-items:center;justify-content:center;border-radius:9px;margin-right:10px;font-size:18px;flex-shrink:0}
.file-icon.dir{background:#fef3cd}
.file-icon.file{background:#e8f0fe}
.file-icon.img{background:#fce4ec}
.file-info{flex:1;min-width:0}
.file-name{font-size:13px;color:var(--txt);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;display:block}
.file-detail{font-size:11px;color:var(--txt2);margin-top:1px}
.file-actions{display:flex;gap:5px;flex-shrink:0;margin-left:6px}
.file-actions button{width:30px;height:30px;border:1px solid var(--bdr);background:var(--card);border-radius:7px;cursor:pointer;font-size:13px;display:flex;align-items:center;justify-content:center}
.file-actions button:active{background:#f0f0f0;transform:scale(.92)}
.file-actions .del:active{background:#fee;border-color:var(--red)}

.empty{text-align:center;padding:50px 20px;color:var(--txt2);font-size:14px}
.upload-area{border:2px dashed var(--bdr);border-radius:var(--r);padding:28px 16px;text-align:center;margin-bottom:12px;cursor:pointer;transition:all .2s;display:none;font-size:13px;color:var(--txt2)}
.upload-area.active{display:block}
.upload-area.dragover{border-color:var(--pri);background:#f0f1ff}
.upload-area input{display:none}
.loading-list{text-align:center;padding:40px 20px;color:var(--txt2);font-size:14px}
.loading-list::after{content:'';display:inline-block;width:14px;height:14px;border:2px solid var(--pri);border-top-color:transparent;border-radius:50%;animation:spin .7s linear infinite;margin-left:8px;vertical-align:middle}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div><h1>Kimi Drive</h1><p>Kimi 沙箱云盘</p></div>
    <div class="hdr-right">
      <span class="conn-badge off" id="connBadge">未连接</span>
      <button class="settings-btn" onclick="showSettings()">&#9881;</button>
    </div>
  </div>

  <div class="status-bar" id="statusBar">
    <div class="status-spinner" id="statusSpinner"></div>
    <span class="status-text" id="statusText"></span>
    <button class="status-close" onclick="hideStatus()">&#10005;</button>
  </div>

  <div class="breadcrumb" id="breadcrumb"></div>
  <div class="toolbar">
    <button class="btn-primary" onclick="toggleUpload()">&#43; 上传</button>
    <button class="btn-secondary" onclick="promptMkdir()">&#128193; 新建</button>
    <button class="btn-secondary" onclick="forceRefresh()">&#8635; 刷新</button>
  </div>
  <div class="upload-area" id="uploadArea">
    <p>点击选择文件或拖拽到此处</p>
    <input type="file" id="fileInput" multiple>
  </div>
  <div class="file-list" id="fileList"><div class="loading-list">加载中</div></div>
</div>

<!-- Settings Modal -->
<div class="modal-overlay" id="settingsModal">
  <div class="modal">
    <h2>&#9881; 设置</h2>
    <label>Kimi Access Token</label>
    <textarea id="tokenInput" placeholder="从 kimi.com DevTools Network 中获取 Authorization 值"></textarea>
    <p style="font-size:11px;color:var(--txt2);margin-top:4px">登录 kimi.com → F12 → Network → 找 ChatService/Chat → 复制 authorization</p>
    <div class="btn-row">
      <button class="btn-cancel" onclick="hideSettings()">取消</button>
      <button class="btn-save" id="saveBtn" onclick="saveSettings()">连接</button>
    </div>
  </div>
</div>

<!-- Preview/Edit Modal -->
<div class="modal-overlay preview-modal" id="previewModal">
  <div class="modal">
    <div class="preview-title" id="previewTitle"></div>
    <div id="previewContent"></div>
    <div class="preview-bar" id="previewBar"></div>
  </div>
</div>

<script>
let currentPath = "";
const IMG_EXTS = new Set(["png","jpg","jpeg","gif","bmp","webp","svg","ico"]);
const TXT_EXTS = new Set(["txt","md","py","js","ts","json","yaml","yml","toml","xml","html","css","sh","bash","conf","cfg","ini","log","csv","env","rst"]);

// ─── Status Bar ───
function showStatus(msg, type="loading") {
  const bar = document.getElementById("statusBar");
  const spinner = document.getElementById("statusSpinner");
  const text = document.getElementById("statusText");
  bar.className = "status-bar show " + type;
  spinner.style.display = type === "loading" ? "block" : "none";
  text.textContent = msg;
}
function hideStatus() { document.getElementById("statusBar").className = "status-bar"; }
function flashStatus(msg, type="success", duration=3000) {
  showStatus(msg, type);
  setTimeout(hideStatus, duration);
}

// ─── Connection Badge ───
function setConnected(ok) {
  const b = document.getElementById("connBadge");
  if (ok) { b.className = "conn-badge on"; b.textContent = "已连接"; }
  else { b.className = "conn-badge off"; b.textContent = "未连接"; }
}

// ─── Settings ───
function showSettings() { document.getElementById("settingsModal").classList.add("show"); }
function hideSettings() { document.getElementById("settingsModal").classList.remove("show"); }

async function saveSettings() {
  const token = document.getElementById("tokenInput").value.trim();
  if (!token) { flashStatus("请输入 Token", "error"); return; }
  const btn = document.getElementById("saveBtn");
  btn.textContent = "连接中...";
  btn.disabled = true;
  showStatus("正在验证 Token 并连接 Kimi...", "loading");
  try {
    const resp = await fetch("/api/config", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({token})
    });
    const data = await resp.json();
    if (data.connected) {
      setConnected(true);
      flashStatus("连接成功！正在加载文件列表...", "success");
      hideSettings();
      loadFiles();
    } else {
      setConnected(false);
      flashStatus(data.error || "连接失败", "error", 5000);
    }
  } catch(e) {
    flashStatus("网络错误", "error");
  }
  btn.textContent = "连接";
  btn.disabled = false;
}

// ─── Init: check token ───
async function checkConnection() {
  try {
    const resp = await fetch("/api/config");
    const cfg = await resp.json();
    setConnected(cfg.has_token);
    if (!cfg.has_token) showStatus("请点击右上角 ⚙ 配置 Token", "info");
  } catch(e) {}
}

// ─── Breadcrumb ───
function updateBreadcrumb() {
  const el = document.getElementById("breadcrumb");
  let html = '<a onclick="navigate(\'\')">&#127968; 根目录</a>';
  if (currentPath) {
    const parts = currentPath.split("/");
    let p = "";
    parts.forEach((s, i) => { p += (i > 0 ? "/" : "") + s; html += ' / <a onclick="navigate(\'' + p + '\')">' + s + '</a>'; });
  }
  el.innerHTML = html;
}
function navigate(p) { currentPath = p; loadFiles(); }

// ─── File List ───
function getExt(name) { return name.includes(".") ? name.split(".").pop().toLowerCase() : ""; }

function fileIcon(f) {
  if (f.is_dir) return '<div class="file-icon dir">&#128193;</div>';
  const ext = getExt(f.name);
  if (IMG_EXTS.has(ext)) return '<div class="file-icon img">&#128247;</div>';
  return '<div class="file-icon file">&#128196;</div>';
}

function formatSize(b) {
  if (b < 1024) return b + " B";
  if (b < 1048576) return (b/1024).toFixed(1) + " KB";
  return (b/1048576).toFixed(1) + " MB";
}

async function loadFiles() {
  updateBreadcrumb();
  const el = document.getElementById("fileList");
  el.innerHTML = '<div class="loading-list">加载中</div>';
  try {
    const resp = await fetch("/api/list?path=" + encodeURIComponent(currentPath));
    const data = await resp.json();
    if (data.loading) { el.innerHTML = '<div class="loading-list">首次加载，正在从 Kimi 获取文件列表</div>'; setTimeout(loadFiles, 3000); return; }
    if (data.error && (!data.files || !data.files.length)) {
      if (data.error.includes("NO_TOKEN")) el.innerHTML = '<div class="empty">请先配置 Token</div>';
      else el.innerHTML = '<div class="empty">' + data.error + '</div>';
      return;
    }
    if (!data.files || data.files.length === 0) { el.innerHTML = '<div class="empty">空文件夹</div>'; return; }
    if (data.cached) hideStatus();

    let html = "";
    data.files.forEach(f => {
      const fpath = currentPath ? currentPath + "/" + f.name : f.name;
      const ext = getExt(f.name);
      const canPreview = !f.is_dir && (IMG_EXTS.has(ext) || TXT_EXTS.has(ext) || !ext);
      const click = f.is_dir ? 'onclick="navigate(\'' + fpath + '\')"'
                   : canPreview ? 'onclick="previewFile(\'' + fpath + '\')"'
                   : 'onclick="downloadFile(\'' + fpath + '\')"';
      const dl = f.is_dir ? '' : '<button onclick="event.stopPropagation();downloadFile(\'' + fpath + '\')" title="下载">&#8615;</button>';
      const del = '<button class="del" onclick="event.stopPropagation();deleteItem(\'' + fpath + '\')" title="删除">&#128465;</button>';
      const detail = f.is_dir ? "文件夹" : formatSize(f.size) + " &middot; " + f.mtime;
      html += '<div class="file-item" ' + click + '>' + fileIcon(f) +
        '<div class="file-info"><span class="file-name">' + f.name + '</span><span class="file-detail">' + detail + '</span></div>' +
        '<div class="file-actions">' + dl + del + '</div></div>';
    });
    el.innerHTML = html;
  } catch(e) { el.innerHTML = '<div class="empty">请求失败</div>'; }
}

async function forceRefresh() {
  showStatus("正在从 Kimi 刷新文件列表...", "loading");
  // 清除服务端缓存
  await fetch("/api/list?path=&force=1");
  loadFiles();
}

// ─── Upload ───
function toggleUpload() { document.getElementById("uploadArea").classList.toggle("active"); }
const uploadArea = document.getElementById("uploadArea");
const fileInput = document.getElementById("fileInput");
uploadArea.addEventListener("click", () => fileInput.click());
uploadArea.addEventListener("dragover", e => { e.preventDefault(); uploadArea.classList.add("dragover"); });
uploadArea.addEventListener("dragleave", () => uploadArea.classList.remove("dragover"));
uploadArea.addEventListener("drop", e => { e.preventDefault(); uploadArea.classList.remove("dragover"); uploadFiles(e.dataTransfer.files); });
fileInput.addEventListener("change", () => { uploadFiles(fileInput.files); fileInput.value = ""; });

async function uploadFiles(files) {
  for (let i = 0; i < files.length; i++) {
    const file = files[i];
    showStatus(`上传中 (${i+1}/${files.length}): ${file.name}`, "loading");
    const form = new FormData();
    form.append("file", file);
    form.append("path", currentPath);
    try {
      const resp = await fetch("/api/upload", { method: "POST", body: form });
      const data = await resp.json();
      if (!data.success) { flashStatus("上传失败: " + (data.error || ""), "error"); return; }
    } catch(e) { flashStatus("上传失败", "error"); return; }
  }
  flashStatus("上传完成！", "success");
  loadFiles();
}

function downloadFile(path) {
  showStatus("下载中: " + path.split("/").pop(), "loading");
  const a = document.createElement("a");
  a.href = "/api/download?path=" + encodeURIComponent(path);
  a.download = "";
  a.click();
  setTimeout(() => flashStatus("下载已开始", "success"), 1000);
}

async function deleteItem(path) {
  if (!confirm("删除 " + path.split("/").pop() + "？")) return;
  showStatus("删除中...", "loading");
  try {
    const resp = await fetch("/api/delete", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({path}) });
    const data = await resp.json();
    if (data.success) { flashStatus("已删除", "success"); loadFiles(); }
    else flashStatus("删除失败", "error");
  } catch(e) { flashStatus("删除失败", "error"); }
}

async function promptMkdir() {
  const name = prompt("文件夹名称:");
  if (!name) return;
  const path = currentPath ? currentPath + "/" + name : name;
  showStatus("创建文件夹: " + name, "loading");
  try {
    const resp = await fetch("/api/mkdir", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({path}) });
    const data = await resp.json();
    if (data.success) { flashStatus("文件夹已创建", "success"); loadFiles(); }
    else flashStatus("创建失败", "error");
  } catch(e) { flashStatus("创建失败", "error"); }
}

// ─── Preview / Edit ───
let previewingPath = "";

async function previewFile(path) {
  previewingPath = path;
  const filename = path.split("/").pop();
  document.getElementById("previewTitle").textContent = filename;
  document.getElementById("previewContent").innerHTML = '<div class="loading-list">加载中</div>';
  document.getElementById("previewBar").innerHTML = '';
  document.getElementById("previewModal").classList.add("show");
  showStatus("加载预览: " + filename, "loading");

  try {
    const resp = await fetch("/api/preview?path=" + encodeURIComponent(path));
    const data = await resp.json();
    hideStatus();

    if (data.error) {
      document.getElementById("previewContent").innerHTML = '<div class="empty">' + data.error + '</div>';
      document.getElementById("previewBar").innerHTML = '<button class="btn-cancel" onclick="closePreview()">关闭</button>';
      return;
    }

    if (data.type === "image") {
      document.getElementById("previewContent").innerHTML = '<img class="preview-img" src="' + data.data + '">';
      document.getElementById("previewBar").innerHTML =
        '<button class="btn-cancel" onclick="closePreview()">关闭</button>' +
        '<button class="btn-save" onclick="downloadFile(\'' + path + '\');closePreview()">下载</button>';
    }
    else if (data.type === "text") {
      document.getElementById("previewContent").innerHTML = '<textarea class="preview-editor" id="editorArea"></textarea>';
      document.getElementById("editorArea").value = data.content;
      document.getElementById("previewBar").innerHTML =
        '<button class="btn-cancel" onclick="closePreview()">关闭</button>' +
        '<button class="btn-save" onclick="saveFile()">保存</button>';
    }
    else {
      document.getElementById("previewContent").innerHTML = '<div class="empty">二进制文件，' + formatSize(data.size) + '</div>';
      document.getElementById("previewBar").innerHTML =
        '<button class="btn-cancel" onclick="closePreview()">关闭</button>' +
        '<button class="btn-save" onclick="downloadFile(\'' + path + '\');closePreview()">下载</button>';
    }
  } catch(e) {
    hideStatus();
    document.getElementById("previewContent").innerHTML = '<div class="empty">加载失败</div>';
    document.getElementById("previewBar").innerHTML = '<button class="btn-cancel" onclick="closePreview()">关闭</button>';
  }
}

function closePreview() { document.getElementById("previewModal").classList.remove("show"); }

async function saveFile() {
  const content = document.getElementById("editorArea").value;
  showStatus("保存中...", "loading");
  try {
    const resp = await fetch("/api/save", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({path: previewingPath, content})
    });
    const data = await resp.json();
    if (data.success) { flashStatus("保存成功", "success"); closePreview(); }
    else flashStatus("保存失败: " + (data.error || ""), "error");
  } catch(e) { flashStatus("保存失败", "error"); }
}

// ─── Init ───
checkConnection();
loadFiles();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=7860, debug=False)
