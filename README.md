# ComfyUI ABCNodes

ComfyUI 自定义节点包，提供图片上传、图片保存、格式转换与工具类节点。

## 安装

将本目录克隆或复制到 ComfyUI 的 `custom_nodes/` 目录下，重启 ComfyUI 即可。

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/ABCwewe/ComfyUI_ABCNodes.git
```

依赖（ComfyUI 环境自带）：`numpy`、`torch`、`Pillow`、`PyYAML`、`requests`。

## 节点列表

### ABC/image

| 节点 | 显示名 | 功能 |
|---|---|---|
| SaveImageWebP | Save Image (WebP) | 将图像保存为 WebP 格式，支持质量、无损/有损、压缩方法设置，预览同为此 WebP 文件 |
| PreviewImageWebP | Preview Image (WebP) | 以 WebP 格式预览图像（临时文件，不保存到输出目录） |
| ImageUpload | Upload Image | 上传图片到临时图床（0x0.st / uguu.se / litterbox.catbox.moe），支持过期时间、重试与回退站点 |
| LoadImageDelete | Load Image (Auto Delete) | 加载输入图片并在加载完成后自动删除源文件 |
| ImageTransformPIL | Image Transform (PIL) | 基于 Pillow 的图像变换：旋转、缩放、翻转、剪切、透视 |

### ABC/file

| 节点 | 显示名 | 功能 |
|---|---|---|
| ListFolderFiles | List Files From Folder | 遍历文件夹下的文件，按文件名排序，按索引选择（支持选择/排除后缀模式） |
| LoadFileFromPath | Load File From Path | 按路径读取文件：图像文件输出 IMAGE，文本文件输出字符串 |
| LoadFolderTxtFiles | Load Folder TXT (Merge) | 读取文件夹下所有 `.txt` 文件（非递归），按自然排序用换行合并为一个字符串 |

### ABC/text

| 节点 | 显示名 | 功能 |
|---|---|---|
| TagDictReplace | Tag Dictionary Replace | 按 `键=值` 字典替换文本，最长键优先、迭代展开，保护 `<wlr:...>` 标记 |
| StringCache | String Cache | 字符串缓存：非空输入覆盖缓存并原样预览/输出，输入为空或未连接时预览/输出缓存值 |

### ABC/lora

| 节点 | 显示名 | 功能 |
|---|---|---|
| DynamicLoraWL | Dynamic LoRA (wlr) | 从文本中的 `<wlr:相对路径:B:C:D>` 动态加载多个 LoRA，并输出剔除标记后的干净文本 |

### ABC/utils

| 节点 | 显示名 | 功能 |
|---|---|---|
| YAMLStringToJson | YAML String To JSON | 将 YAML 字符串转换为 JSON 字符串 |
| ShortenURL | Shorten URL | 将长 URL 缩短为短链（1pt.co / urlfy.org），支持自定义后缀、重试与回退站点 |

## 节点说明

### Save Image (WebP)

将输入图像保存为 `.webp` 文件到 ComfyUI 的 `output/` 目录。前端预览显示的就是保存的 WebP 文件本身。

- `filename_prefix`：文件名前缀，支持 `%width%`、`%height%`、`%year%` 等占位符，也可包含子目录（如 `ABC/WebP`）
- `quality`：有损压缩质量（1–100，默认 90）
- `lossless`：是否使用无损压缩（默认关闭）
- `method`：压缩方法（0–6，越大越慢但压缩率越高，默认 4）

批处理输入的每一帧会分别保存为独立文件。工作流信息（prompt / extra_pnginfo）会以 EXIF 形式写入 WebP 元数据，可通过 `--disable-metadata` 启动参数关闭。

### Preview Image (WebP)

与 Save Image (WebP) 相同的 WebP 编码，但保存到 ComfyUI 的 `temp/` 目录（`type: "temp"`），仅用于工作流内预览，不写入输出目录。前端预览显示的就是该 WebP 文件本身。

### List Files From Folder

遍历文件夹的直接子文件（不递归子目录），按文件名自然排序（`file2` < `file10`），按索引取一个文件。

- `folder_path`：文件夹路径，绝对或相对（相对路径基于 ComfyUI 工作目录解析），输出为绝对路径
- `mode`：`选择`（默认）— 仅保留匹配后缀的文件；`排除` — 剔除匹配后缀的文件
- `extensions`：后缀名列表，逗号分隔，大小写不敏感，可带前导点（`png, .JPG, webp`）；留空时选择模式返回全部、排除模式不排除任何
- `index`：排序后的文件索引（从 0 开始），越界时输出空字符串

输出：`(file_path, file_name, file_stem, index)`。路径为空或目录不存在时抛出错误。

### Load File From Path

按路径读取单个文件，输出类型为 `*`（任意类型），可连接 IMAGE 或 STRING 下游。

- 路径解析：绝对路径 → 工作目录相对路径 → ComfyUI `input/` 目录，按序尝试
- 图像文件（png/jpg/jpeg/webp/gif/bmp/tif/tiff）→ IMAGE 张量（GIF 多帧合并为批）
- 其他文件 → UTF-8 文本字符串（无法解码的字节以替换符代替）
- 文件不存在时抛出错误，列出所有尝试过的路径

### Load Folder TXT (Merge)

读取文件夹下（不递归子目录）所有 `.txt` 文件，按文件名自然排序（`file2` < `file10`），用换行合并为一个字符串。

- `folder_path`：绝对路径 → ComfyUI 工作目录相对路径 → `input/` 目录，按序解析
- 文件编码按 UTF-8（兼容 BOM）读取；`CRLF`/`CR` 统一为 `LF`
- 每个文件去掉首尾空行后拼接，文件之间只保留一个换行，文件内部空行保留
- 目录为空时输出空字符串并打印警告；路径不存在或不是目录时报错

### Tag Dictionary Replace

输入每行一个 `键=值` 的字典和待替换文本，输出替换后的字符串。

- 按第一个 `=` 切分；空行、无 `=` 行、空键跳过；重复键后出现的覆盖先前的
- 键按长度降序匹配，每个位置取最长命中键，因此 `异色达妮娅` 不会被 `达妮娅` 截断
- 纯字面匹配、区分大小写、可出现在任意位置；`ams` 也会命中 `hamster` 内部
- 替换结果继续参与匹配，直到某一轮没有任何命中，支持 `娅娅→达妮娅→完整 tag` 这类别名链
- 扫描时整段跳过 `<wlr:...>`，LoRA 路径中的角色名不会被二次替换
- 循环（`A=B,B=A`）或无限增长（`a→aa`）时打印警告并返回当前结果；最大 100 轮、结果上限 1 MiB

### String Cache

字符串缓存节点：一个输入一个输出。参考 ComfyUI 自带的 PreviewAny 节点，在节点上提供只读文本预览框（支持 Plain text / Markdown 模式）。

- **输入输出**：左侧一个输入接口 `text`（`STRING`，可选连接），右侧一个输出接口 `text`（`STRING`）。
- **缓存逻辑**：
  - 第一次输入非空字符串后，将字符串缓存到节点中并输出。
  - 下一次输入为空（未连接、传入空字符串或纯空白）时，自动输出缓存值。
  - 下一次输入为非空时，将缓存替换为新输入的字符串并输出。
  - 首次运行且无输入时，输出空字符串。
- **文本预览框**：参考 ComfyUI 原生 PreviewAny 控件实现，支持实时展示当前输出/缓存的字符串，并提供纯文本/Markdown 渲染切换。
- **缓存范围与生命周期**：按节点实例（unique_id）隔离保存在内存中，重启 ComfyUI 后清空。
- **输出节点机制**：支持作为终端节点（`OUTPUT_NODE`）独立触发执行，并在每次运行均可刷新前端预览。

### Dynamic LoRA (wlr)

从输入文本中解析 `<wlr:相对路径:B:C:D>` 并依次加载 LoRA。

- `A`：`models/loras` 下的相对路径，不带扩展名也可；`\` 与 `/` 均可，自动忽略大小写差异，扩展名（`.safetensors` 等）可省略
- `B`：LoRA 总权重，空则为 `1`
- `C`：UNet 权重，空或等于 `1` 时使用 `B`
- `D`：CLIP 权重，空或等于 `1` 时使用 `B`
- 例如 `:0.8:1:1` → UNet 0.8 / CLIP 0.8；`<wlr:A:0.8:0:1>` → UNet 0 / CLIP 0.8
- 标记按出现顺序叠加；同一路径在一次执行中只读取一次
- 路径缺失、权重非法、标记字段数不是四个时直接报错
- 输出 `clean_text`：删除所有 `<wlr:...>` 及紧随的一个逗号/空白，折叠多余逗号与空格，保留换行；没有标记时原样返回输入文本

### Upload Image

将图像编码为 PNG / JPG / WebP / GIF 后上传到临时文件托管服务，返回 `(url, status, success)`。

- 支持过期时间（1h / 12h / 24h / 72h）与失败重试（最多 5 次）
- 可指定回退站点，主站点失败时自动切换
- litterbox 返回 HTTP 500 时会自动改用 urllib 手动构造 multipart 重试

### Load Image (Auto Delete)

功能与内置 LoadImage 一致，但在加载完成后立即从 `input/` 目录删除源文件。`IS_CHANGED` 在文件已删除时返回 `nan`，避免缓存导致不重新执行。

### Image Transform (PIL)

基于 Pillow 的图像变换节点：

- `rotate`：旋转（expand 扩展画布，可指定填充色）
- `resize`：缩放，可选择保持宽高比
- `flip_h` / `flip_v`：水平 / 垂直翻转
- `shear`：剪切变换
- `perspective`：透视变换，四角以归一化坐标指定（`0,0` 到 `1,1`），支持 `original`（原画布裁剪）/ `expand`（扩展画布）/ `fit`（缩放适配）三种输出方式

输出 `(image, mask)`，mask 为 alpha 通道转换为 ComfyUI 蒙版格式。

### YAML String To JSON

输入 YAML 文本，输出等价 JSON 字符串。解析失败时抛出包含错误信息的异常。

### Shorten URL

将长 URL 缩短，支持 1pt.co（可自定义短链后缀）与 urlfy.org。输入无协议前缀时自动补全 `https://`，支持重试与回退站点，返回 `(short_url, status, success)`。

## 许可证

[GPL-3.0](./LICENSE)