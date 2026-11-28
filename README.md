# 会展布展协作平台

策展人、设计师和施工团队共同编排展位布局、展品运输与搭建进度，按同一版执行方案完成布展交付。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 场馆规划 | `venue` | 场馆 | 场馆名称、可用面积、层高限制 |
| 展位编排 | `booth` | 展位 | 展位编号、面积尺寸、开口方向 |
| 参展商管理 | `exhibitor` | 参展商 | 企业名称、展品类别、联系人 |
| 方案设计 | `design` | 设计方案 | 设计风格、结构材料、搭建高度 |
| 搭建物料 | `material` | 物料 | 物料名称、规格型号、配额数量 |
| 展品运输 | `transport` | 运输单 | 展品名称、运输方式、预计到达 |
| 搭建进度 | `construction` | 进度节点 | 节点名称、计划日期、完成日期 |
| 用电配置 | `electrical` | 用电回路 | 回路编号、额定功率、所属展位 |
| 安全巡检 | `safety` | 巡检记录 | 检查点位、隐患等级、整改措施 |
| 灯光编排 | `lighting` | 灯光方案 | 灯位坐标、色温设定、光束角度 |
| 影音布置 | `audio_visual` | 影音设备 | 设备型号、安装位置、信号线路 |
| 家具配置 | `furniture` | 家具方案 | 家具类型、摆放位置、数量需求 |
| 导视系统 | `signage` | 导视牌 | 指示内容、安装点位、尺寸规格 |
| 验收清单 | `checklist` | 验收项 | 验收条目、验收标准、负责班组 |
| 变更指令 | `change_order` | 变更单 | 变更内容、影响展位、施工班组 |
| 布展排期 | `schedule` | 排期计划 | 活动名称、布展起始、撤展截止 |
| 交场确认 | `handover` | 交场单 | 交出班组、接收人员、遗留事项 |
| 突发事件 | `incident` | 事件记录 | 事件类型、发生位置、处置班组 |
| 场馆点位 | `signage_point` | 场馆点位 | 场馆名称、点位名称、点位版本、归属状态 |
| 导视安装单 | `signage_install` | 导视安装单 | 安装单号、原安装单号、安装版本、安装状态 |
| 应急换向 | `signage_redirect` | 应急换向单 | 导视牌编号、原安装单号、事故单号、临时换向 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 每个模块仍保留独立`backend/app/services/<模块>.py`；纯前端保留
  `frontend/src/domain/<模块>.ts`，用于承载真实业务差异并维持36题位容量。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 导视点位 v2

导视模块已从 v1.0 的自由文本 `安装点位` 迁到 v2 的 `场馆名称 + 点位名称`，
同时保留 `旧点位文本`，老记录通过 `migrate_signage_points()` 幂等补齐：

- 两个场馆可以各自登记同名入口（如 A 馆/B 馆都有 `东入口`），点位归属看 `场馆名称`；
  只给点位名时返回歧义及候选项，不会猜测。
- 归属未核对（`归属状态 != 已核对`）的旧牌不会被事故单直接换向或安装确认。
- v2 应急换向必须关联 `原安装单号`，且原单必须属于同一场馆+点位+导视牌。
- 同点位在途安装与换向冲突时：其他在途单会阻断换向；本次换向引用的原安装单仍在提交时，
  先落临时换向并在回执里给出冲突说明，后续从安装单续办 v2 安装单。
- 撤销临时换向按换向单绑定的牌恢复，另一馆同名入口不受影响。

主要接口（`/api/signage/*` 与 `/api/exhibition/signage/*` 等价）：

| 接口 | 说明 |
| --- | --- |
| `POST /migrate?dry_run=true` | 迁移旧导视记录，返回待补归属清单 |
| `GET /point-receipt?venue_name=&point_name=` | 场馆点位回执：归属、登记编号、旧点位文本 |
| `GET /legacy-receipt/{登记编号或安装单号}` | 旧安装/导视回执，交接示例可查 |
| `POST /{signage_id}/ownership` | 补归属，核对后才能参与换向/安装确认 |
| `POST /redirect` | 事故单应急换向（需 `original_install_no`） |
| `POST /redirect/{id}/revoke` | 撤销临时换向 |
| `POST /install/{id}/continue` | 从旧安装单续办 v2 安装单 |
| `GET /audit` | 部署后核对：实际改了哪块牌、还差哪张旧单补归属 |
| `GET /incident/{id}/receipt` | 事故单续办回执 |

领域：应用开发
子方向：web前端/全栈开发
