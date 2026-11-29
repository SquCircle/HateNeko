# HateNeko

**KittenN作品 → LÖVE 11.5 的编译器与运行时。**

当前版本 **`0.7.2`**：核心运行时、Python 编译器、回归测试、单作品打包链路已可用。

仅支持大部分**本地**KN积木，云端、硬件不支持。声明的支持范围内的全量支持性仍待检验。

## 快速开始

环境：Python 3、Lua 5.1、LuaJIT、LÖVE 11.5（真机/桌面运行需要）。

**一条命令搞定：作品名即可，不用写路径**（把 `.bcmkn` 放进 `bcmkn/`（没有需新建），名字就是作品名）：

```sh
# 仓库根目录
./kn build mywork        # bcmkn/mywork.bcmkn → works/mywork.lua → builds/mywork.love
./kn build               # 不给名字：用 conf.lua 里的 STARTUP.work
./kn build mywork --key-sim --diag    # 屏幕键盘默认显示 + 真机取证
./kn build mywork --force             # 强制重新编译
./kn build mywork -o /tmp/mywork.love # 自定义输出
./kn list                # 看有哪些 bcmkn / 编译产物 / 已有包

# 也可以分步（player/ 内或任意目录都行）
python3 player/tools/kn.py compile mywork   # 只编译 → works/mywork.lua
python3 player/tools/kn.py pack mywork      # 只打包 → builds/mywork.love

# 跑起来：用 LÖVE 打开 player/（conf.lua 的 STARTUP.work 换成作品名，或直接跑打包好的 .love）
love player
```

作品参数也可以写路径：`./kn build bcmkn/mywork.bcmkn`、`./kn pack works/mywork.lua`。

`--key-sim`：包内键盘面板（WASD/方向键）默认显示；**右上角 KEY 开关**随时切换显隐。
`--diag`：写入 `diag.on`，真机逐帧取证。

## 友情链接

- **[NekoC](https://github.com/NekoX-Lab/NekoC)**：允许使用ts/js编写KN作品并编译的工具链；包含更快速的KN播放器。
