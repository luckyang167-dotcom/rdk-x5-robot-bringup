# rdk-x5-robot-bringup：RDK X5 机器人主控部署与软硬件联调

> Bringing up the LEAP_ROS_PRO robot stack on a D-Robotics RDK X5 (Ubuntu 22.04 + ROS 2 Humble): building the workspace within 3 GB of RAM, fixing a tf2 version mismatch, debugging the micro-ROS serial link to the ESP32-S3, and a Claude Code skill that lets an agent run commands on the board over SSH or the serial console.

LEAP_ROS_PRO 机器人原本用 RK3566 做上位机。这里记录把它的 ROS 2 软件栈搬到 D-Robotics RDK X5 上的过程：编译部署、遇到的问题和排查方法，以及为此写的一个 Claude Code Skill，让 Agent 可以直接在开发板上执行命令。

机器人软件栈和仿真在主仓库 [leap-ros-pro-sim2real](https://github.com/luckyang167-dotcom/leap-ros-pro-sim2real)。厂商工作空间 `chuyun_ws` 来自 <https://github.com/czu963889306-dev/chuyun_ws>（GPL-2.0），本仓库不包含它的源码。

## 环境

| 项 | 值 |
|---|---|
| 开发板 | RDK X5，RDK OS 3.5.0，Ubuntu 22.04 + ROS 2 Humble（`/opt/ros/humble`、`/opt/tros/humble`） |
| 资源 | 8 核，约 3 GB 内存 + 4 GB swap，32 GB SD 卡 |
| 下位机 | ESP32-S3 驱动板，micro-ROS（UDP 或 UART），发布 `/odom`、`/imu`、`/scan`，订阅 `/cmd_vel` |
| 笔记本 | Ubuntu 26.04 + ROS 2 Lyrical（和开发板不是同一个发行版，命令跑错机器结果会完全不同） |

## 1. 编译部署

工作空间有 11 个功能包（`chuyun_bringup`、`chuyun_navigation2`、`leap_interfaces`、`micro_ros_agent`、`slam_gmapping` 等）。3 GB 内存同时编译多个 C++ 包会耗尽内存，所以限制为 2 个并行任务，放到后台跑并写日志：

```bash
cd ~/chuyun_ws && source /opt/ros/humble/setup.bash
nohup bash -c "MAKEFLAGS=-j2 colcon build --parallel-workers 2 --continue-on-error \
  --packages-skip astra_camera astra_camera_msgs chuyun_opencv" > ~/build.log 2>&1 &
tail -n 20 ~/build.log; pgrep -f "colcon build" >/dev/null && echo RUNNING || echo DONE
```

- 跳过 `astra_camera`：这台车用 RV1103 的 HTTP 相机，不需要深度相机驱动。
- 跳过 `chuyun_opencv`：演示包，它的构建文件引用了不存在的 `README.md`，机器人运行不需要它。
- `--continue-on-error`：一个包失败不会让其他包停下。第一次编译 11 个包里 10 个成功。

## 2. 问题一：`slam_gmapping` 编译失败（tf2 版本错配）

- **现象**：只有 `slam_gmapping` 编译失败，报找不到头文件。
- **原因**：安装依赖时 `apt` 装上了较新的 `tf2_geometry_msgs`（0.25.24），它需要一个只有新版 `tf2_ros` 才有的头文件，而开发板上的 `tf2_ros` 还是 0.25.15。问题出在系统包版本，不在工作空间代码。
- **处理**：把全部 `ros-humble-tf2*` 升级到同一版本，然后只重编失败的包：

```bash
dpkg -l 'ros-humble-tf2*' | awk '/^ii/{print $2, $3}'            # 先看版本是否一致
sudo apt-get install --only-upgrade $(dpkg -l 'ros-humble-tf2*' | awk '/^ii/{print $2}')
MAKEFLAGS=-j2 colcon build --packages-select slam_gmapping       # 1 分 14 秒，无错误
```

升级只改动了 11 个旧的 tf2 包，没有新装或删除其他包；之后 12 个 tf2 包都是 0.25.24，`ros2 pkg list` 能找到全部 11 个机器人功能包，工作空间加载无警告。

## 3. 问题二：micro-ROS 串口握手一直不成功

- **现象**：用 Type-C 线把 ESP32 接到开发板，发送启动口令、启动 agent 后始终没有话题。
- **排查**：在这个串口上监听，同时按 ESP32 的 RESET，读到启动日志：
  - `GPIO 44 and 43 are used as console UART I/O pins`：Type-C 口经 CH340 接的是 UART0（GPIO43/44），只输出调试日志。
  - `Runtime config: comm=microros_uart, chassis=mecanum`：固件本身配置正确，micro-ROS 走的是 UART2（GPIO37/38，460800 波特率），而那两个引脚什么都没接。
- **原因**：启动口令被发到了日志口，ESP32 不在那里接收口令。另外打开这个 USB 串口时 CH340 的自动复位线路会让 ESP32 重启。
- **方案**：用 RDK X5 40 针排针上的 UART1（3.3 V，`/dev/ttyS1`）直接连 ESP32 的 UART2，TX/RX 交叉：

| ESP32「串口」4 针接口 | RDK X5 40 针 |
|---|---|
| 37（ESP32 TX） | 10 号（RXD） |
| 38（ESP32 RX） | 8 号（TXD） |
| G（GND） | 6 号（GND） |

```bash
stty -F /dev/ttyS1 460800 raw -echo && printf 'MATURO_MICROROS_START\n' > /dev/ttyS1
ros2 run micro_ros_agent micro_ros_agent serial --dev /dev/ttyS1 -b 460800
```

两边都是 3.3 V 电平，不需要电平转换。不想接线时也可以用 Wi-Fi（UDP，出厂默认）：ESP32 只支持 2.4 GHz，手机热点要设成 2.4 GHz，并在 ESP32 网页后台把 agent 地址改成开发板的 IP、端口 8888。

## 4. 让 Agent 直接操作开发板：`rdk-x5-board` Skill

调试时多次出现「把开发板上的命令敲进了笔记本终端」的情况（两边一个是 Humble、一个是 Lyrical，结果完全不同）。于是写了 [`skill/rdk-x5-board`](skill/rdk-x5-board)，让 Claude Code 自己在板子上执行命令：

```bash
python3 scripts/board.py status                       # 先看 SSH / 串口哪个可用、波特率、sudo 状态
python3 scripts/board.py run -- 'df -h /; hostname -I'
python3 scripts/board.py run --timeout 600 -- 'cd ~/chuyun_ws && ls install'
python3 scripts/board.py update-ip                    # IP 变了：经串口读 hostname -I，更新 ~/.ssh/config
python3 scripts/board.py tail-serial --seconds 20     # 上电时看启动日志
```

- **SSH 优先，串口回退**：SSH 不通时自动走 `/dev/ttyUSB0` 串口控制台，并返回远端命令的退出码。
- **自动探测波特率**：控制台波特率在不同启动之间会变（见过 115200 和 921600），脚本依次探测 115200 / 921600 / 1500000，选能读出正常文本的那个并缓存。
- **串口防丢字**：921600 下长输出会丢字节，所以重要结果让板子自己过滤后只回传一行结论（`grep -c`、`md5sum` 等）。
- **长任务后台化**：编译、apt、launch 都用 `nohup ... &` 写日志再轮询，避免阻塞唯一的串口 shell。
- **安全边界**：Agent 从不输入密码；重启、改网络、刷固件、启动会让机器人运动的节点之前先问用户。

安装：把 `skill/rdk-x5-board` 复制到 `~/.claude/skills/`，然后由用户自己运行一次 `bash scripts/setup_ssh.sh`（生成密钥、写 `~/.ssh/config` 的 `Host rdkx5`、安装公钥）。注意这个脚本还会给开发板的 `sunrise` 用户开启免密 sudo，方便 Agent 装包；如果开发板接入的不是自己可控的网络，请先评估这一点。

## 许可

Apache-2.0，见 [LICENSE](LICENSE)。
