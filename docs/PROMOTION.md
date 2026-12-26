# 开源推广与发布文案包（Promotion Pack）

本文档用于配合 [palomo-lex/LocalDesensitizer](https://github.com/palomo-lex/LocalDesensitizer) 进行 GitHub 仓库配置、版本发布与社媒传播。

---

## 1. GitHub 仓库配置建议

- **About Description（简介）**：
  `100% local offline desktop desensitization tool for law firms & enterprises (DOCX/XLSX/PPTX/PDF/OCR). Supports contracts, A-share/HKEX IPO prospectuses, and legal instruments.`
- **推荐 Topics 标签**：
  `legal-tech` `privacy` `redaction` `anonymization` `pii` `offline-first` `compliance` `docx` `pdf` `ocr` `python` `fastapi` `pywebview` `chinese-nlp`

---

## 2. GitHub Release `v0.1.0` 发布说明模板

> 发布步骤：进入 GitHub 仓库 → **Releases** → **Draft a new release** → Tag 填 `v0.1.0`，并将本地构建的 `dist/LocalDesensitizer-Windows-x64.zip` 作为附件上传。

```markdown
### LocalDesensitizer v0.1.0 首发

面向律所、企业法务与资本市场团队的 **100% 本地离线** 文档脱敏桌面工具。

#### 亮点功能
- **6 类格式原地脱敏**：`.docx`（正文/跨 run/嵌套表/页眉页脚/批注/脚注/文本框/修订痕迹）、`.xlsx`（保公式）、`.pptx`（含备注）、`.pdf`（底层真脱敏 + 扫描页离线 OCR + 电子红章遮盖）、图片 OCR + OpenCV 红章遮盖、`.txt/.md`。
- **3 档垂直预设**：常规合同/章程、IPO 招股书（港股简繁/A股/英文双语 + 释义简称自动联动 + 监管白名单）、诉讼/仲裁/公证法律文书（案号/律师执业证/车牌/司法白名单）。
- **双脱敏策略**：`AI 可逆代号`（`[公司A]` + `mapping.json` 一键还原） / `对外交付掩码`（`张某`、`138****8000`、`某有限公司`）。
- **合规交付闭环**：批量上传/选文件夹统一编号、实时进度条、自动擦除 Office/PDF 元数据、导出前二次复扫并生成零明文合规报告。

#### 使用方式
下载附件 `LocalDesensitizer-Windows-x64.zip`，解压后双击 `LocalDesensitizer.exe` 即可运行（可选双击 `创建桌面快捷方式.bat`）。全程离线，无需安装 Python。
```

---

## 3. 公众号 / 知乎 / 即刻 / 小红书推广文案

### 版本 A：专业务实版（适合公众号 / 知乎 / 律所内部分享）
> **开源了一个 100% 本地离线的法律文档脱敏工具：合同、招股书、判决书都能用**
>
> 平时用 AI 审合同、看招股书、梳判决书，大家最头疼的不是 AI 不会写，而是**合规上不能直接把客户文件传上去**。手工查替换又慢又容易漏——尤其是 Word 的批注/修订痕迹、页眉页脚、PDF 底层文字层、文档元数据（作者/公司）以及扫描件上的红章。
>
> 我做并开源了 **LocalDesensitizer**（MIT 协议，Windows 双击即用，100% 本地离线）：
> - **格式全**：Word / Excel（保公式）/ PPT（含备注）/ PDF（底层真脱敏 + 扫描件 OCR）/ 图片（自动遮盖红章）/ TXT / MD；
> - **懂法律场景**：内置「常规合同/章程」「IPO 招股书（港股简繁 + A 股 + 英文双语）」「诉讼/仲裁/公证法律文书」三档预设，自动联动 `以下简称`/`释义表`，并保护证监会、港交所、法院、仲裁委等白名单机构不误伤；
> - **能闭环**：支持「AI 可逆代号（`[公司A]` 审完一键还原）」与「对外交付掩码（`张某`/`138****8000`）」双策略，支持多文件/整文件夹批量统一编号、实时进度条、自动擦除元数据、导出前二次复扫并生成零明文合规审计报告。
>
> 压测参考：1,000 份合同与判决书约 3.1 秒跑完（0 漏检、0 误伤、0 还原误差）；500 页级招股书 Word 约 4 秒；10,000 行含公式 Excel 约 7.7 秒。
>
> 源码与下载：https://github.com/palomo-lex/LocalDesensitizer

### 版本 B：简短种草版（适合即刻 / 小红书 / 朋友圈）
> 做法律/投行/法务的朋友，如果你也担心把合同、招股书、判决书直接丢给 AI 存在合规风险，可以试试我开源的 **LocalDesensitizer** 👇
>
> ✅ 纯本地离线运行，不联网、不覆盖原文件
> ✅ Word（连批注/修订/文本框/元数据都清）/ Excel（保公式）/ PPT / PDF / 扫描件 OCR + 自动遮盖红章
> ✅ 三档预设：合同章程 · 港股/A股招股书（自动联动以下简称）· 诉讼仲裁文书
> ✅ 一键拖入整批文件或文件夹，审完用 `mapping.json` 一键还原
>
> GitHub 开源（MIT）：https://github.com/palomo-lex/LocalDesensitizer
