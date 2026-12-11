# Prinest-DL ✦ 天蓝次元 Pinterest 画集下载器

一个使用 **Python + PySide6** 构建的桌面端 Pinterest 图片预览与批量下载工具，采用**天蓝色渐变 + 二次元元素**的明亮简洁 UI 设计。

## ✨ 主要功能

- **链接解析与图片预览**：支持粘贴 Pinterest 链接（包括 `news_hub` 精选推送、单张 Pin、画板 Board、用户主页、搜索链接）或直接输入关键词搜索，以响应式画廊网格预览高清缩略图与分辨率。
- **自由勾选与原图下载**：支持单选、全选、取消全选、反选、双击查看大图，并优先下载 `originals` 原图（失败自动回退至 `736x` 高清图）。
- **账号登录与收藏夹同步**：内置 Chromium 登录窗口（`QWebEngineView`），支持邮箱、Google 等登录方式并持久化保存登录状态；登录后可浏览自己的所有公开与私密收藏夹（Boards），支持预览或一键下载整个收藏夹。
- **动态页面提取**：针对需要登录或动态渲染的页面（如 `news_hub`），自动通过内置浏览器会话提取页面图片。

## 🛠️ 本地运行

```bash
pip install -r requirements.txt
python main.py
```

## 📦 打包为 EXE

```bash
pyinstaller --clean --noconfirm build_exe.spec
```
打包产物位于 `dist/Prinest-DL.exe`。
