# 自定义屏幕页面

把 480×360 的 HTML 文件放进此目录，页面库就能发现它。可以直接写 HTML，也可以用模板起步。

```sh
neos75ctl new my_dial --title "调谐器" --layout blank --json
neos75ctl check my_dial -o shot.png --json
neos75ctl pages add my_dial --json
```

最后一步把页面加入旋钮循环，也可以在桌面应用中添加。模板能直接引用 `../neos/neos.css`、`../widgets/data.js` 和 `../official/jpg/`。

## 让动画按时间走

实时 HTML 页默认从 12 FPS 起步。服务根据渲染与传输耗时调速，静止后减少刷新。页面无需填写帧率，也不用自己设定时器。

支持局部刷新的屏幕会自动按 16×16 像素分块更新，无需在 HTML 中标注动画区域。服务会过滤大范围重绘产生的轻微色差，按上次实际发送的画面累积变化。转动大图或整屏渐变仍会占用较多带宽。

下面是一个完整的独立页面。光标每秒移动 80 像素，转动旋钮可以改变方向，按下可以暂停。保存为 `my_dial.html` 即可使用。

```html
<!doctype html>
<meta charset="utf-8">
<title>调谐器</title>
<body data-knob-input style="margin:0;background:#172128">
  <div id="needle" style="width:4px;height:120px;margin-top:120px;background:#ffad64"></div>
  <script>
    let x = 238, direction = 1, paused = false
    const needle = document.getElementById("needle")
    function draw() {
      needle.style.transform = `translateX(${x}px)`
    }
    window.neos75Update = ({ frame }) => {
      if (frame?.active) {
        const distance = paused ? 0 : 80 * frame.dt_ms / 1000
        x = (x + direction * (distance % 476) + 476) % 476
        for (const { gesture } of frame.inputs) {
          if (gesture === "cw") direction = 1
          if (gesture === "ccw") direction = -1
          if (gesture === "press") paused = !paused
        }
      }
      draw()
    }
    draw()
  </script>
</body>
```

- 使用模板的页面在 `window.render` 里读 `DATA.frame` 即可。`data.js` 已经实现了 `window.neos75Update`。
- 首次显示和切回来时 `dt_ms` 为 0。缓存更新时 `active` 为假，预览时可能没有 `frame`。这些时候只绘制当前状态。
- 如需交互，在页面上声明 `data-knob-input`，再由用户把所需手势设为「交给当前页面」。仅前台页面能收到这些手势。建议给屏幕旋钮保留翻页操作。macOS 非独占监听时，系统也可能响应音量键。

更多字段和布局示例见[页面开发手册](../../.claude/skills/neos75-screen/reference.md)。
