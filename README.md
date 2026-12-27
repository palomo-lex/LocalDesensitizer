# 本地合规脱敏（LocalDesensitizer）

[![Offline](https://img.shields.io/badge/Offline-100%25%20Local-10b981.svg)](#安全与合规声明)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab.svg)](#快速开始)
[![Platform](https://img.shields.io/badge/Platform-Windows%20Desktop-0078d4.svg)](#打包与分发)
[![License](https://img.shields.io/badge/License-MIT-slate.svg)](LICENSE)

面向**律所、企业法务**的 **100% 本地离线** 文档脱敏桌面工具。  
零云端 API 调用、不覆盖原始文件，解决「把合同 / 章程 / 招股书 / 法律文书交给外部 AI 前的合规脱敏与一键还原」刚需。

```mermaid
flowchart LR
    A["原始文件 / 文件夹<br/>(Word / Excel / PPT / PDF / 图片)"] --> B["LocalDesensitizer<br/>100% 本地离线引擎"]
    B --> C["脱敏交付包 ZIP<br/>脱敏文件 + mapping.json + 合规报告"]
    C --> D["外部 AI 审阅 / 翻译 / 总结"]
    D --> E["载入 mapping.json<br/>一键还原真实主体与数据"]
```

---

## 核心特性

### 1. 全办公格式原地脱敏（保留排版与结构）
| 格式 | 核心能力 | 可逆还原 |
|---|---|---|
| **Word (`.docx`)** | 跨 `<w:r>` run 原地替换（保留粗体等格式）、嵌套表格（含左列标签上下文）、页眉/页脚、**批注、脚注/尾注、文本框、修订痕迹（`w:ins`/`w:del`）** | ✅ |
| **Excel (`.xlsx`)** | 仅脱敏文本单元格，**完整保留 `=` 公式与数值** | ✅ |
| **PPT (`.pptx`)** | 幻灯片正文、组合图形、表格、演讲者备注 | ✅ |
| **PDF (`.pdf`)** | 文字型页 **底层文本流真脱敏**（彻底移除原文字符）；扫描页调用本地离线 `RapidOCR`；含嵌入图片的文字页自动检测电子红章并抹除像素；附带可粘贴给 AI 的脱敏 `.txt` | 文本还原 |
| **图片 (`.png`/`.jpg`/`.bmp`/`.webp`/`.tif`)** | 离线 `RapidOCR` 识别涂黑 + **OpenCV 红章自动遮盖** + 导出提取文本 `.txt` | 文本还原 |
| **文本 (`.txt`/`.md`)** | 自动识别 UTF-8 / GB18030 编码，输出 UTF-8 | ✅ |

### 2. 三大垂直场景预设（一键切换）
- **常规合同 / 章程**：企业/机构、自然人（法律角色锚点 + `jieba` 词性标注 + 法律停用词过滤）、18 位身份证（GB 11643 校验位）、统一社会信用代码（USCC）、银行账号、手机/固话（含 `+852`）、邮箱、地址、金额（可选）、自定义敏感词。
- **IPO 招股书（港股简繁 / A股 / 英文）**：
  - 自动预扫描并联动 **释义表 / `以下简称` / `以下簡稱` / `means`** 提取的简称；
  - 支持中英双语与离岸实体（`Limited / Ltd. / Inc. / Holdings Limited / L.P. / LLP`）及英文/拼音人名；
  - 支持 HKID、回乡证/护照/台胞证、PRC/HK 诉讼案号、专利/软著/不动产权证号；
  - 内置 **监管与交易所白名单**（中国证监会、港交所、香港证监会、上交所/深交所/北交所及繁体/英文对应机构默认免脱敏）。
- **诉讼 / 仲裁 / 公证法律文书**：
  - 扩充原告、被告、第三人、上诉人、被申请人、被执行人、委托诉讼代理人、辩护人、仲裁员、审判长、书记员、公证员等角色锚点；
  - 支持 `（）`/`〔〕`/`[]` 括号的法院、仲裁与公证案号；
  - 支持律师执业证号、车牌号（含新能源）及**动态司法/仲裁机构白名单**（`XX人民法院`/`XX仲裁委员会`/`XX公证处` 等免误伤）。

### 3. 双脱敏策略与企业级交付闭环
- **双策略一键切换**：
  - `AI 可逆代号`（默认）：替换为 `[公司A]` / `[自然人1]`，导出 `mapping.json`，AI 审完后可一键还原文本或文档。
  - `对外交付掩码`（不可逆）：替换为 `张某`、`138****8000`、`110105********002X`、`某有限公司`、`*** Limited`，自动不导出 `mapping.json`。
- **批量上传 + 文件夹选择 + 实时进度条**：一次拖入多个文件或选择整个文件夹（自动跳过 `~$` 临时锁文件），同批次共享一套稳定占位符编号；后台异步执行并实时展示处理进度。
- **元数据擦除 + 二次复扫 + 合规审计报告**：默认清空 `.docx` / `.xlsx` / `.pptx` / `.pdf` 的作者、修改人、公司、标题等隐藏属性；导出前自动执行残余明文二次复扫，生成**不含敏感明文**的 `audit_report.json` 与可打印 `脱敏合规报告.html`（含 SHA-256 哈希与离线声明）。
- **本地偏好记忆**：通过 `localStorage` 自动记住常用预设、策略、勾选类别与自定义词，支持一键重置。

---

## 大规模压测实测数据（离线合成语料）

基于 `scripts/massive_scale_test.py` 在本地 Windows 环境实测（**累计 `55,231` 处敏感实体替换，总耗时 `35.801s`**）：

| 测试场景 | 规模 | 命中数 | 耗时 | 关键校验 |
|---|---|---:|---:|---|
| 1,000 份法律文档（`.txt`） | 700 合同/章程 + 300 判决/仲裁/公证 | `9,900` | `3.115s`（`321 份/秒`） | 漏检 `0` / 白名单误伤 `0` / 还原误差 `0` |
| 20 组跨格式批量包 | `100` 份文件（`.txt`/`.docx`/`.xlsx`/`.pptx`/`.pdf`） | `120` | `2.263s` | 残留 `0` / 跨文件编号误差 `0` / 元数据误差 `0` |
| 500 页级招股书（`.docx`） | 5,000 段 + 80 表 + 80 批注 + 80 脚注 + 50 修订 + 30 文本框 | `3,695` | `3.991s` | 残留 `0` / 元数据清零 `true` |
| 200 页双语招股书（`.pdf`） | 200 页底层真脱敏 | `1,400` | `1.677s` | 残留 `0` / 元数据清零 `true` |
| 10,000 行股东台账（`.xlsx`） | 10,000 行 + `=SUM(C2:C10001)` 公式 | `39,576` | `7.693s` | 公式保留 `true` / 元数据清零 `true` |
| 100 页路演文稿（`.pptx`） | 100 页跨 run 正文 + 表格 + 演讲者备注 | `500` | `0.344s` | 残留 `0` / 元数据清零 `true` / 还原 `500` 处 |
| 20 张 OCR + 红章图（`.png`） | 10 张文字 OCR + 10 张圆形红章 | `40` | `13.231s` | OCR 漏检 `0` / 红章像素残留 `0` |

自动化校验：`uv run pytest -v` **`38 passed`**；硬闸口 `uv run python -m desensitizer.gate --stage all` **`rc=0`（0 违规）**。

---

## 快速开始

### Windows 桌面版直接下载（免安装，推荐）
前往 [Releases 页面](https://github.com/palomo-lex/LocalDesensitizer/releases/latest) 下载 `LocalDesensitizer-Windows-x64.zip`，解压后双击 `本地合规脱敏\本地合规脱敏.exe` 即可使用（内置独立桌面窗口与离线 OCR，无需安装 Python 或任何环境）。

### 源码运行（需要 Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)）
```powershell
git clone https://github.com/palomo-lex/LocalDesensitizer.git
cd LocalDesensitizer
uv sync

# 启动 Windows 原生桌面窗口（Edge WebView2）
uv run local-desensitizer

# 或在系统浏览器中调试
uv run local-desensitizer --web
```

### 测试与硬闸口校验
```powershell
uv run pytest -v                               # 全量 38 项回归测试
uv run python -m desensitizer.gate --stage all # 硬闸口（通过 rc=0 / 违规 rc=2）
uv run python scripts/benchmark_stress.py      # 基准压测
uv run python scripts/massive_scale_test.py    # 超大规模压测
```

### 打包与分发（Windows）
```powershell
uv run python scripts/build_exe.py
```
产出物：
- `dist/本地合规脱敏/本地合规脱敏.exe`（免安装独立运行目录，附带 `创建桌面快捷方式.bat`）
- `dist/LocalDesensitizer-Windows-x64.zip`（便携压缩包）
- 安装向导脚本：`scripts/installer.iss`（安装 [Inno Setup 6](https://jrsoftware.org/isdl.php) 后执行 `iscc scripts\installer.iss` 即可生成标准 Setup 安装包）

---

## 安全与合规声明
- 后端服务**严格绑定 `127.0.0.1` 随机本地端口**，不监听公网、无任何遥测上报、无外部 API 调用。
- 所有处理均产出新文件，**从不覆盖原始文档**；合规审计报告不含任何敏感明文。
- 面向**极度模糊扫描件、低对比度复印件或复杂非标简称**，建议先使用「扫描预览」抽检确认后再一键导出。

## License
[MIT License](LICENSE)
