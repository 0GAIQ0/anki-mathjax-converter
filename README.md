# Anki 闪卡 LaTeX → MathJax 清洗与多牌组合并工具

一款轻量的桌面小工具（基于 Python 标准库 `tkinter`，零第三方运行时依赖），用于将 CSV 闪卡中的 LaTeX 数学公式清洗并转写为 **Anki 原生支持的 MathJax 语法**，同时利用 **Anki 2.1.54+ 文件头注释指令**将多个 CSV 一键合并并分发到不同的牌组 / 子牌组与标签中。

## 核心功能

1. **LaTeX 自动清洗与 MathJax 转写**
   - 行内公式 `$...$` → `\(...\)`，块级公式 `$$...$$` → `\[...\]`
   - 兼容旧版 Anki `[latex]...[/latex]`、`[$]...[/$]`、`[$$]...[/$$]` 标签
   - 自动将公式内的比较运算符 `<`、`>` 转为 `\lt`、`\gt`，防止被 Anki HTML 解析器误识别为标签
   - 可选开启 **Cloze 填空安全**（将 `}}` 拆分为 `} }`）与 **HTML 换行模式**（换行转 `<br>`）
   - 自动识别 `UTF-8` / `UTF-8-BOM` / `GB18030 (GBK)` 等常见中文编码，统一输出无 BOM 的纯 UTF-8 文件
   - 自动检测未闭合的 `$` 符号并给出具体行列警告

2. **Anki 2.1.54+ 文件头指令与多文件合并**
   - 默认支持将多个 CSV 文件合并为单个文件，并在顶部自动写入标准文件头：
     ```text
     #separator:comma
     #html:false
     #deck column:3
     #tags column:4
     ```
   - 在 Anki 2.1.54+ 中只需导入一次合并后的 CSV，即可自动创建对应牌组（含多级子牌组）并绑定标签
   - 同样支持「分别导出为独立 CSV 文件」模式，且对已带 `#` 文件头的 CSV 支持幂等重复清洗

3. **可视化牌组、子牌组（`::`）与标签编辑**
   - **默认文件名即牌组名**：不修改时默认使用各 CSV 文件名作为牌组名；勾选「包含子文件夹」时自动将子目录映射为父牌组
   - **双击单元格直接编辑**：支持 `Enter` 跳至下一行、`Tab` 切换牌组与标签列，自动规范化中文双冒号 `：：` 为 `::`
   - **批量父子牌组与标签操作**：一键添加父牌组前缀、剥离顶层父牌组、批量追加/覆盖/清空标签
   - **实时牌组层级预览树**：右侧面板实时展示父子牌组树，支持点击节点筛选文件或整棵子树重命名

## 使用方式

### 方式一：直接使用独立 EXE（无需安装 Python）
前往本仓库的 **Releases** 页面下载 `AnkiMathJaxConverter-win64.exe`，双击即可直接运行图形界面。

### 方式二：从源码运行
需要 Python 3.8+（Windows 自带 `tkinter`）：

```powershell
# 启动图形界面（或直接双击 启动转换工具.bat）
python anki_mathjax_converter.py

# 命令行批量清洗并合并为单个带文件头的 CSV
python anki_mathjax_converter.py ".\测试样例\原始CSV样例" -m "合并闪卡.csv" --parent-deck "期末复习" --tags "重点 公式"
```

## 自行打包 EXE

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --onefile --windowed --name "Anki_MathJax转换工具" anki_mathjax_converter.py
```
打包完成后可在 `dist\Anki_MathJax转换工具.exe` 获取独立可执行文件。
