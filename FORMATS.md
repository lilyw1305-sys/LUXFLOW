# Lux 文件格式

文件中的 JSON 均为 UTF-8。长度以毫米计，节目和片段编辑时间以整数毫秒计。坐标按画布 `x` 向右、`y` 向下定义。ID 在各自的对象列表中唯一，使用 1 至 128 位英文字母、数字、下划线或连字符。描述 JSON 大小上限为 64 MiB。

| 扩展名 | 用途 | 当前桌面入口 |
| --- | --- | --- |
| `.luxproj` | 可编辑的完整工程 | 打开 v1–v4，含可编程灯效时保存 v4，其余保存 v3 |
| `.luxmap` | 可复用的布灯、接线和播放器配置 | 独立编辑或导入工程，打开 v1–v2，保存 v2 |
| `.ledc` | 一台设备的一个 TF 节目 | 导出节目包，或用「打开文件…」校验并查看设备输出摘要 |
| `.luxplay` | 含布灯坐标的旧桌面播放文件 | 用「打开文件…」回放 v1–v2 |
| `.luxtf` | 一台设备的旧版原始帧归档 | 用 `python -m lux.tf_playback` 读取与核对 |

## `.luxproj` 工程

工程为支持 ZIP64 的 ZIP 容器。v3 和 v4 写入器依次写入 `mimetype` 和 `project.json`。

| 容器条目 | 内容 |
| --- | --- |
| `mimetype` | 固定字节 `application/vnd.luxeditor.project` |
| `project.json` | `format` 为 `luxproj`，写入 `version` 为 `3` 或 `4`，以及 `id`、`name`、`layout`、`programs`、`assets`、`presets` |

`layout` 包含 `name`、`points`、`fixtures`、`players` 和编辑网格间距 `grid_mm`。旧文件缺省每格 5 mm。网格以 `(0, 0)` 为原点，灯珠编辑时落在横纵间距的整数倍坐标。灯位字段为 `id`、`x_mm`、`y_mm`、`group`、`controller`、`port`、`index`、`fixture_id`。灯组字段为 `id`、`name`、`kind`、`vertices`，`kind` 支持 `strip`、`block`、`screen`、`irregular`。

每个 `players` 条目包含 `number`（不区分字母大小写的唯一设备编号）、`name`、`confirmed`（现场配置是否确认）及固定四项的 `ports`。设备编号由 1–32 个英文字母、数字、下划线或连字符组成，首字符为字母或数字。端口字段为 `pixel_count`（0–512）、`pixel_type`（`RGB` 或 `RGBW`）、`color_order` 和 `extract_white`。点位通过 `controller` 关联设备编号，通过 `port`（`1`–`4` 或 `DATA1`–`DATA4`）及从 1 开始的 `index` 关联实际灯珠。可使用空接线字段和序号 `0` 暂存未分配灯位。

`programs` 存放 `id`、`name`、`duration_ms`、`fps`、`track_count`、`clips`。`track_count` 为旧版轨道元数据，缺省为 3。`clips` 存放 `id`、`name`、`kind`、`source`、`track`、`start_ms`、`duration_ms`、`source_in_ms`、`fade_in_ms`、`fade_out_ms`、`target_groups`、`opacity`、`blend`、`params`。`kind` 为 `effect` 时，`source` 是效果名，为 `video` 时是素材 ID。`track` 为 `0` 至 `31` 的合成层级，`0` 在底层。编辑器按 `target_groups` 显示分组轨道。空列表 `[]` 作用于全部灯位，`[""]` 只作用于未分组灯位。旧版多分组片段保留同一份片段数据，应用时按各目标分组的并集渲染。片段区间为左闭右开，`blend` 为 `normal` 或 `add`。

效果片段可选 `until_end: true`，此时终点取所在节目的 `duration_ms`，淡出也以该终点计算。缺省为 `false`，终点取片段的 `start_ms + duration_ms`。视频片段使用固定时长。

片段可用 `params.fade_curve: "smooth"` 为淡入淡出启用平滑曲线，将线性强度比例 `t` 转为 `t² × (3 − 2t)`。缺省时采用线性曲线。AI 生成的逐组渐灭使用平滑曲线。

效果片段可选 `effect_group_id`。非空值使用普通 ID 格式，同一节目中使用相同 ID 的片段须使用相同的 `source`。编辑器同步修改它们的 `params`。各片段的时间、包络、合成和灯位分组独立。缺省或空字符串表示独立片段。

`assets` 存放 `id`、`name`、`duration_ms`、`width`、`height`、`path`。在工程目录或其子目录内的文件以工程目录为基准记录相对路径，其他视频记录绝对路径。缺失视频的记录和片段依然可读写，可用新的路径重新关联。

v1 和 v2 工程把原始视频存于 ZIP 的 `assets/<id>` 条目，`assets` 元数据以 `suffix` 记录视频文件后缀。新版读取器把这些视频解到临时目录供编辑使用，保存时迁移到目标工程旁的「工程名-素材」目录。

`presets` 存放 `id`、`name`、`effect`、`params`。`name` 是用户填写的显示名称，`effect` 和效果片段的 `source` 使用下表的标识。缺省参数由渲染器补全。`color`、`color2` 均为 `#RRGGBB`。速度 `speed` 以周/秒计，`direction` 以度计，`width` 和 `density` 使用 0–1 的比例。

| `effect` | 效果 | 默认 `params` |
| --- | --- | --- |
| `solid` | 纯色 | `color=#00D9FF` |
| `breath` | 呼吸 | `color=#00D9FF`，`color2=#000000`，`speed=0.75` |
| `blink` | 闪烁 | `color=#00D9FF`，`color2=#000000`，`speed=2`，`width=0.5` |
| `flow` | 流水 | `color=#00D9FF`，`color2=#000000`，`speed=0.75`，`direction=0`，`width=0.4` |
| `chase` | 追逐 | `color=#00D9FF`，`color2=#000000`，`speed=1`，`direction=0`，`width=0.33` |
| `rainbow` | 彩虹 | `speed=0.25`，`direction=0` |
| `gradient` | 渐变 | `color=#00D9FF`，`color2=#883BFA`，`direction=0` |
| `ripple` | 波纹 | `color=#00D9FF`，`color2=#000000`，`speed=0.7`，`width=0.5` |
| `sparkle` | 随机闪点 | `color=#FFFFFF`，`color2=#000000`，`speed=8`，`density=0.18` |

v4 可保存 `effect` 或片段 `source` 为 `procedural` 的可编程灯效。`params.definition` 保存 `version: 1`、`code` 和可选的 `parameters`。`parameters` 以参数名为键。颜色参数字段为 `type: "color"`、`label` 和 `default`。数值参数字段为 `type: "number"`、`label`、`default`、`min` 和 `max`。`params.values` 可覆盖这些默认值。保存到素材库和添加到时间轴时各保留一份定义及参数值。

灯效程序使用 `x`、`y` 获取目标灯位的归一化坐标，`i` 和 `u` 分别表示归一化布灯顺序和物理接线顺序。`t` 为片段秒数，`p` 为有效帧的归一化进度，`seed` 为每颗灯的稳定随机值。程序须向 `out` 输出 RGB 颜色，可向 `alpha` 输出透明度。两者范围均为 0–1。程序采用编辑器内置的数学语法，支持赋值、表达式条件与固定次数循环。单个效果最多声明 16 个参数。详见 [灯效程序校验与渲染](lux/procedural.py)。

内置灯效片段和自定义预设可在 `params` 中保存 `pixel_fill`，例如 `{"basis":"rows","order":"reverse","duration_ms":30000}` 表示从底到顶，30 秒整行填满。`duration_ms` 是相对于片段起点的填满用时（毫秒），最迟在片段最后一个有效帧填满。`order` 可取 `forward`（正向）、`reverse`（反向）、`outside_in`（从两端向中间）、`inside_out`（从中间向两端）。

`basis` 缺省为 `wiring`（按播放器编号、端口、灯珠地址排序）。其他取值为 `rows`（自上而下的横行）、`columns`（自左向右的竖列）、`radial`（自目标中心向外）或 `axis`（沿指定角度排序）。`angle` 仅用于 `axis`，默认 0° 朝右，90° 朝下。空间排序值相同的灯珠同时显示。可选 `steps` 为 1–1024，将相邻批次合并至最多指定的格数。可选 `keyframes` 为 2–16 个 `[时间比例,进度比例]`，首尾须为 `[0,0]` 和 `[1,1]`。时间严格递增，进度可停留。未填区域保持透明，已填区域继续显示片段效果。`pixel_fill` 缺省或为 `null` 时关闭填充。

视频片段的 `params.fit` 为 `contain`（默认，等比适应）、`cover`（等比填充）或 `stretch`（拉伸）。`scale`、`brightness` 和 `contrast` 默认为 `1`，`rotation` 默认为 `0` 度。裁切边界 `crop_left`、`crop_top`、`crop_right`、`crop_bottom` 使用原视频宽高的比例，默认依次为 `0, 0, 1, 1`，并满足右大于左、下大于上。

「收集工程和素材」写入独立工程，包含当前工程中的全部素材条目。已复制的视频和缺失视频的预留路径都位于副本的 `素材` 目录内，使用相对路径。同一源文件的多次引用可共享一个文件，项目 ID、素材 ID 和片段引用保留。交付时复制整个收集目录。

## `.luxmap` 施工图

整个文件为一个 UTF-8 JSON 对象。`format` 为 `luxmap`，当前 `version` 为 `2`，`unit` 为 `mm`，`layout` 与工程中的结构相同。文件可保存布灯和播放器的配置草稿。导入节目工程时，将该 `layout` 作为工程内的副本保存。

上位机可打开 v1 的 `.luxproj` 和 `.luxmap`。旧灯位和地址原样保留，可识别的播放器与端口会生成待确认配置，灯数建议值取原最大序号并限制在 512。色序建议为 `GRB`，需对照现场确认。

## `.luxplay` 播放文件

| 文件偏移 | 大小 | 内容 |
| --- | --- | --- |
| 0 | 8 字节 | ASCII `LUXPLAY` 加零字节，即 `4C 55 58 50 4C 41 59 00` |
| 8 | 4 字节 | 小端无符号整数，当前版本 `2` |
| 12 | 4 字节 | 小端无符号整数，索引 JSON 字节数 |
| 16 | 索引长度 | UTF-8 JSON，包含 `pixel_format`（`RGB24`）、`layout` 和 `programs` |
| 16 + 索引长度 | 剩余字节 | 各节目数据按索引顺序连续存放 |

`layout.points` 按控制器、端口、接线序号排列。控制器和端口标签先按纯 ASCII 数字标签的数值排序，再按其余标签的 Unicode `casefold` 值排序。相同排序值用标签原文排序。标签首尾空白在接线匹配与排序时忽略。

节目索引项含 `id`、`name`、`fps`、`frame_count`、`offset`。`offset` 相对于节目数据区起点，第一项为 0。每帧固定为 `灯珠数 × 3` 字节，各灯珠写入 R、G、B 三个无符号 8 位通道。第 `i` 帧从 `数据区起点 + offset + i × 每帧字节数` 读取，`i` 从 0 开始，采样时间为 `i / fps` 秒。帧数为 `ceil(duration_ms × fps / 1000)`。

每个节目最后一帧后紧接一个 4 字节小端 CRC-32，按节目全部帧字节依序计算，与 Python `zlib.crc32` 一致。下一节目从该校验值之后开始。播放器可按偏移直接读取帧，并流式验证节目校验值。

v2 可记录跳号的布灯，每帧只保存图中实际布置的灯位。读取器也可打开 v1 的 RGB24 播放文件。

## `.ledc` LightNodeV2 TF 播放文件

上位机的 TF 导出统一使用无损压缩 `.ledc`。每个 `player-设备编号` 目录独立保存对应设备的播放文件，编号以所选节目顺序为准。包根目录的 `节目清单.csv` 使用 UTF-8 BOM 编码，每个节目、每台设备各占一行。表头为 `节目编号,节目名称,帧率,帧数,时长(ms),设备编号,设备名称,文件路径`。节目编号从 `001` 起，路径相对于包根目录，例如 `player-A/001.ledc`。清单供交付时核对，TF 卡复制对应设备目录内的文件。文件头、帧编码、索引和解码示例见 [LEDC_FORMAT.md](LEDC_FORMAT.md)。

## 旧版归档 `.luxtf` v1

归档样例中的 `player-设备编号/001.luxtf` 对应一台设备的一个节目。不同设备使用同一个节目编号、帧率与帧数。

| 偏移 | 大小 | 字段 |
| --- | --- | --- |
| 0 | 8 | `LUXTF` 后接 3 个零字节 |
| 8 | 2 | 版本，当前为 `1` |
| 10 | 2 | 帧率，1–60 |
| 12 | 4 | 节目编号，从 `1` 开始 |
| 16 | 4 | 总帧数 |
| 20 | 4 | 每帧字节数 |
| 24 | 24 | DATA1 到 DATA4 的配置，每路 6 字节 |
| 48 | `总帧数 × 每帧字节数` | 帧数据 |
| 帧数据末尾 | 4 | 仅覆盖帧数据的 CRC-32 |

整数为小端无符号。每路配置为 2 字节灯珠数和 4 字节 ASCII 色序。RGB 色序以零字节填满，例如 `47 52 42 00`，RGBW 色序占满 4 字节。色序必须为对应通道的排列。

每帧按 DATA1 至 DATA4 拼接，每路按物理地址 `1` 至配置颗数输出，每颗灯珠的通道已按色序排列。一帧的字节数为各路 `灯珠数 × 通道数` 之和。停用端口占 0 字节，启用端口的预留地址与尾部空位填零。RGBW 自动提白时，`W = min(R, G, B)`，RGB 各减去 W。关闭提白时，W 为零。固件使用文件中的色序字节直接驱动各端口。

第 `i` 帧从 `48 + i × 每帧字节数` 读取，`i` 从 0 开始。CRC-32 与 Python `zlib.crc32` 一致。总文件长度等于 `48 + 总帧数 × 每帧字节数 + 4`。

可在 PyCharm Terminal 运行参考读取器检查格式和校验值。

```powershell
.\.venv\Scripts\python.exe -m lux.tf_playback ".\player-A\001.luxtf"
```

归档读取器位于 `lux/tf_playback.py`。请将命令参数替换为你自己的旧版播放文件路径。
