"""Chinese source strings and the English UI catalog."""

ENGLISH = dict(row.split("|", 1) for row in """
INFINILOG — 高性能串口示波器|INFINILOG — Serial oscilloscope
设置|Settings
通用设置|Settings
界面|Appearance
语言（重启生效）|Language (restart required)
工作台|Workbench
经典|Classic
主题|Theme
文字缩放|Text scale
刷新频率|Refresh rate
使用说明|Help
INFINILOG 使用说明|INFINILOG Help
连接|Connect
断开|Disconnect
未连接|Disconnected
已断开 · 历史保留|Disconnected · history retained
演示数据|Demo data
停止演示|Stop demo
端口|Port
刷新串口列表|Refresh serial ports
未发现串口|No serial ports found
波特率|Baud rate
协议|Protocol
串口参数|Serial parameters
数据位|Data bits
校验|Parity
停止位|Stop bits
流控|Flow control
采样率|Sample rate
按接收时间|Host receive time
填写设备的固定采样率，可按该频率重建波形时间轴。|Enter the device sample rate to reconstruct the waveform time axis.
无|None
奇校验|Odd parity
偶校验|Even parity
JustFloat（浮点）|JustFloat (float)
FireWater（文本）|FireWater (text)
RawData（原始）|RawData (raw)
显示|Display
波形|Waveform
采集|Capture
时间窗|Time window
历史缓冲|History buffer
吸附|Snap
吸附波形|Snap to curve
吸附范围|Snap radius
吸附模式|Snap mode
吸附最近一点|Nearest point
最近一点|Nearest point
X 轴全曲线|All curves at X
X 轴全曲线读数|All curves at X
吸附标签|Snap label
标签显示在吸附点旁边|Show label next to the point
缩放 X 轴时取消“跟随最新”|Stop following on X zoom
拖动时取消“跟随最新”|Stop following on drag
缩放联动|Zoom behavior
拖动联动|Drag behavior
窗口大小|Panel sizes
重置所有窗口大小|Reset panel sizes
历史持久化|History persistence
关闭时保存、启动时加载历史|Save on close and load on startup
模式|Mode
时间|Time
数值|Value
时间戳|Timestamp
原始数据时间戳|Timestamp raw data
通道|Channels
通道数据|Channel data
重置名称|Reset names
停止接收|Pause reception
继续接收|Resume reception
冻结画面|Freeze display
继续刷新|Resume display
开始录制 CSV|Record CSV
结束录制并导出|Stop and export
正在导出 CSV…|Exporting CSV…
录制收到的波形帧，结束后自动生成 CSV 文件|Record waveform samples and export to CSV when stopped
原始数据|Raw data
文本|Text
十六进制|Hex
行尾|Line ending
发送|Send
发送内容|Payload
输入要发送的内容…  Ctrl+回车 发送|Enter payload… Ctrl+Enter to send
标记|Markers
显示标记|Show markers
显示标记名称|Show marker names
标记名称|Marker names
添加当前时间标记|Mark latest time
删除选中标记|Delete selected markers
显示名称|Show names
清除全部标记|Clear markers
名称|Name
删除|Delete
删除此标记|Delete marker
添加标记|Add marker
在此处添加标记…|Add marker here…
显示/隐藏时间段选区|Toggle selection
缩放到时间段选区|Zoom to selection
导出时间段选区 CSV…|Export selection to CSV…
导出图片…|Export image…
查看全部|Fit all
X 轴|X axis
Y 轴|Y axis
自动缩放|Auto range
关闭自动缩放|Disable auto range
鼠标模式|Mouse mode
平移|Pan
框选缩放|Box zoom
显示网格|Show grid
自适应|Fit Y
全屏|Maximize
分屏|Restore
自动 Y|Auto Y
跟随最新|Follow live
末端读数|End values
十字光标|Crosshair
全选|Select all
前 4 路|First four
新建工作区|New workspace
关闭工作区|Close workspace
清空|Clear
复制|Copy
关闭|Close
应用|Apply
取消|Cancel
确定|OK
串口错误|Serial error
串口不可用|Serial port unavailable
没有串口|No serial ports
确认端口|Confirm port
请先连接真实串口后再发送。|Connect a serial port before sending.
发送请求未入队，串口尚未打开或发送队列已满|Send was not queued. The port is closed or the queue is full.
请选择串口|Select a serial port
波特率必须是正整数。|Baud rate must be a positive integer.
CSV 导出失败|CSV export failed
正在录制波形|Recording samples
请先完成当前 CSV 任务|Wait for the current CSV task to finish
请先显示时间段选区并拖动两端|Show the selection and drag its handles first
选区内没有历史数据|The selection contains no samples
选择录制结束后保存的 CSV 文件|Choose where to save the recording
导出时间段选区|Export selection
0 帧/秒|0 frames/s
接收 0 B|RX 0 B
发送 0 B|TX 0 B
帧 0|Frames 0
重同步 0|Resync 0
拖动两端缩放时间轴，拖动中间移动显示窗口|Drag either handle to zoom, or drag the selection to pan
拖动调整最下方子窗口高度|Drag to resize the bottom row
波形窗口名称（可改）|Editable waveform title
只按当前窗口内的数据缩放 Y（不改 X）|Fit the Y axis to visible samples
在它后面新建子窗口|Insert a waveform panel after this one
覆盖/还原当前波形窗口|Maximize or restore this waveform
覆盖当前标签页|Maximize in this workspace
还原分屏|Restore split view
关闭这个波形窗口|Close this waveform
在每条曲线右端显示通道名和当前值|Label each curve with its latest value
鼠标移动时显示 X/Y 虚线，并在左上角显示坐标|Show crosshairs and coordinates under the pointer
拖动到子窗口可把该通道加入|Drag onto a waveform to add this channel
临时名称，仅本工具显示；改完回车或点别处生效|Edit the display name. Press Enter or click elsewhere to save.
在所有波形窗口中显示 / 隐藏|Show or hide this channel in all waveforms
把所有通道名恢复为 通道1、通道2 ...|Restore default channel names
鼠标靠近曲线时自动吸附到最近的数据点，并显示通道名和值|Snap to nearby samples and show the channel name and value
只冻结绘图刷新，串口和缓冲继续接收|Freeze the plot while capture continues
程序错误|Application error
命令|Commands
命令组|Group
新增|New
编辑|Edit
导入|Import
导出|Export
注释|Notes
载入到发送框|Load into composer
确认删除命令？|Delete the selected command?
命令文件无效|Invalid command file
AI 读取|AI reads
启动本地接口|Start local API
停止本地接口|Stop local API
复制请求命令|Copy request command
显示读取区间|Show range on plots
本地接口已停止|Local API is stopped
尚无读取记录|No reads yet
接口启动失败|Could not start API
采样点|Samples
读取者|Reader
最新值|Latest value
完整名称|Full name
""".strip().splitlines())

_language = "zh"


def set_language(language):
    global _language
    _language = language


def tr(chinese, english=None):
    return ENGLISH.get(chinese, english or chinese) if _language == "en" else chinese


def is_english():
    return _language == "en"
