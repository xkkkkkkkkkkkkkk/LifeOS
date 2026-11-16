# Phase 4 交付报告：首页界面重构

> 范围：`web/index.html`、`web/styles.css`、`web/app.js` · 无后端改动 · 无数据迁移

## 1. 目标与约束

- 保留 FastAPI + 原生 ES Module + 手写 CSS 技术栈，不迁移 React，不引入 shadcn 或构建链。
- 首页承担「今天要做什么」的判断，不做成数据大屏；所有数字都来自真实 `/api/overview`。
- 顶部导航固定为 6 项双语：首页 Home、目标 Goals、任务 Tasks、日程 Calendar、健康 Health、记忆 Memory。
- 对话与宠物降为侧栏次级入口，不占主导航；首页主体不再有宠物卡片。
- 宠物只保留右下角浮动形象，图片背景透明，不参与首页文档流。
- 视觉走低饱和莫兰迪：默认浅色，可切深色；5 套主色在会话内即时切换，主题不写入数据库或 localStorage。

## 2. 页面结构

首页自上而下：

1. 问候 + 日期 + 两个主操作（新建任务 / 跟 Agent 说说）。
2. 今日概览卡：安排数、完成数、一句节奏提示、右侧完成度环。
3. 四张统计卡：今日完成、本周任务、活跃目标、待确认。
4. 双列内容：
   - 左：今日重点、近期日程、长期目标进度；
   - 右：AI 洞察、待确认提案、健康与精力。
5. 页脚数据说明。

桌面 ≥1200px 时，右侧出现竖排快捷锚点（概览 / 重点 / 日程 / 目标 / 精力）；更窄时隐藏，避免与底部导航、宠物、主题按钮叠加。移动端由 6 项固定底栏承担导航。

## 3. 设计令牌与主题

- 语义变量集中在 `:root`：`--bg`、`--surface`、`--ink`、`--line`、`--primary`、`--warn`、`--danger`、圆角、阴影、间距。
- 5 套配色：`mist` 雾蓝、`sage` 鼠尾草、`rose` 烟粉、`oat` 燕麦、`lilac` 灰紫；只改主色、浅色底与背景光晕。
- 深色通过 `html[data-theme="dark"]` 覆盖同一组变量，每套配色另有深色主色微调。
- 字体：PingFang SC / 微软雅黑 / Noto Sans SC；正文 13–15px，标题 clamp(26–31px)，数字等宽。
- 卡片内边距 24px，模块间距 24px，手机 16px；hover 仅 `scale(1.01)`，动画 ≤200ms。
- `prefers-reduced-motion: reduce` 下关闭过渡与位移。

## 4. 关键实现

| 文件 | 改动 |
| --- | --- |
| `web/index.html` | `data-theme` / `data-palette` 初始值；双语导航容器；侧栏次级链接；左下角风格面板；资源版本号 |
| `web/styles.css` | 全量设计令牌；5 套配色与深色；侧栏/卡片/按钮/徽章；首页模块；快捷锚点；风格面板；透明宠物 dock；880px 与 1200px 响应式 |
| `web/app.js` | 6 项双语 `NAV`；`knownRoute` 保留 chat/pet 次级路由；`viewToday` 重写；`viewMemory`；主题函数；锚点观察器与点击锁；宠物 dock 空态隐藏与移动端缩小 |

细节：

- 锚点点击后先平滑滚动并聚焦目标 section，900ms 内不被 IntersectionObserver 抢回高亮。
- 无宠物时 `#pet-dock` 直接隐藏，首页不出现「尚未创建」浮层；有宠物时显示形象 + 名称/等级/心情/精力。
- 移动端宠物缩到 68px、隐藏文字胶囊，只保留可拖拽形象，避免遮挡正文。
- 待确认提案卡改用 `--warn` 混合色，深色下不再出现白底浅字的硬编码问题。
- 健康页精力环轨道改用 `--surface`，深色下不再闪白。

## 5. 验证结果（Chrome CDP，1440 / 900 / 768 / 390 / 360 / 320）

| 项目 | 结果 |
| --- | --- |
| 控制台异常 / 资源错误 | 0 |
| 横向溢出 | 全部宽度为 false |
| 导航项 | 6 项，双语正常 |
| 首页 section | 7 个，快捷锚点 5 个 |
| 锚点 | 滚动生效，焦点落到 `home-goals`，`aria-current` 正确 |
| 主题 | 浅色 ↔ 深色、5 套配色切换生效，`aria-pressed` 同步 |
| 键盘焦点 | Tab 到导航项显示 2px 主色 outline |
| 减少动态 | `transition-duration: 0s`，媒体查询命中 |
| 平板 900 | 侧栏模式，统计卡 2×2，无浮动快捷条 |
| 平板 768 | 底栏模式，内容宽 728，统计卡 2×2 |
| 手机 390 / 360 / 320 | 底栏模式，统计卡 2×2，底部留白 104px |
| 真实宠物（8848） | dock 130×178，右/下均不出屏，文字胶囊无溢出 |
| 宠物移动端 | 68px，文字胶囊隐藏，位于底栏上方 |
| 记忆页 | 6 条记录正常读取，深色对比正常 |

截图目录：`outputs/lifeos-home/`

- `home-desktop-light.png` / `home-desktop-light-full.png`
- `home-desktop-dark-sage.png` / `home-desktop-dark-full.png`
- `home-tablet.png`、`home-mobile.png`、`home-mobile-full.png`、`home-mobile-dark.png`
- `home-desktop-anchor.png`、`style-panel.png`、`focus-keyboard.png`
- `real-pet-dock.png`、`real-pet-mobile.png`
- `memory-light.png`、`memory-dark.png`、`goals-dark.png`、`health-dark.png`
- `chat-pet.png`、`pet-page.png`

## 6. 已知限制

- 主题与配色按设计只在当前会话生效，刷新回到雾蓝浅色。
- 记忆页只读，本轮不提供新增/删除入口。
- 目标、任务、日程、健康、对话、宠物页未重排，只继承新令牌；其中健康环与提案卡的深色硬编码已修复。
- 移动端仍按「左列内容 → 右列内容」堆叠，AI 洞察与待确认提案位于长期目标之后。
- 真实库宠物名称为演示数据「1」，截图中的名称不代表产品文案。
- 未引入 Node/Playwright，验证依赖 Chrome CDP 脚本与人工查看截图。
