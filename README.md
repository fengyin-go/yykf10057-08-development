# 数据校验规则引擎

接收各数据源提交的校验任务，按规则集分配可过期的校验租约，核对校验报告与异常记录。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 异常证据归档

留存策略除登记外，还负责把**已确认的失败材料**持久留档。归档编号沿用异常明细的登记编号，转档后报告与档案中的编号保持一致；在线副本先与档案共存，二次清理时再释放。

```sh
# 转档：报告下已确认的异常进入归档台账（草稿/待确认/已撤回不转档，重复转档幂等）
curl -X POST 'http://127.0.0.1:8000/api/archive/transfer?report_id=17'
# 复核调阅：凭原归档编号取得与原报告对应的失败原因，并留下调阅历史
curl 'http://127.0.0.1:8000/api/archive/evidence/R4?reviewer=审查员&reason=复核'
# 受理复核：在办期间该证据的在线副本被挂住，二次清理不得释放
curl -X POST 'http://127.0.0.1:8000/api/archive/reviews?archive_no=R4&reviewer=审查员'
# 二次清理：仅释放指定报告下无在办调阅的在线副本，不触碰保留期内的其他报告
curl -X POST 'http://127.0.0.1:8000/api/archive/cleanup?report_id=17'
# 撤销归档：取样有误撤回时，单条证据退回活动台账，同报告其他归档保留
curl -X POST 'http://127.0.0.1:8000/api/archive/revoke?archive_no=R4' \
  -H 'Content-Type: application/json' -d '{"reviewer":"复核员","reason":"取样有误撤回"}'
# 报告视角：同一报告下各条证据的实际归属、在线副本状态与历史调阅
curl 'http://127.0.0.1:8000/api/archive/reports/17'
```

要点：

- 共存期同一条证据只计一条；在线副本释放后，质量统计、任务快照与管道概览仍通过归档台账取得失败证据。
- 清理按 `report_id` 限定范围；存在「已受理」复核的证据进入挂起名单并随响应返回，活动台账行原样保留。
- 撤销归档要求先办结在办复核；撤销后归档记录保留为「已撤销」留痕，活动台账证据回到「待确认」。
- 归档台账与复核台账同时挂在通用资源接口下：`GET /api/archive`、`GET /api/archive_review` 支持列表、筛选与导出。
