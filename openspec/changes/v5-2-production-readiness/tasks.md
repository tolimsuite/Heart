# Tasks: V5-2 生产就绪基线

> 状态：已完成（2026-12-18）；行为增量已合并进 openspec/specs，验收记录见 memory-gateway/docs/v5-2-production-readiness.md。

## 1. 前期核对与 OpenSpec
- [x] 核对根 OpenSpec 规范、现有 10 个能力域与生产检查表
- [x] 在独立 pgvector:pg17 容器与项目 venv 验证真实 PostgreSQL/pgvector 测试初次通过，并发现 schema_migration 记录缺口
- [x] 完成 proposal/design/specs/tasks 变更件

## 2. PostgreSQL 迁移执行器与版本记录
- [x] 新增 `app/infrastructure/persistence/migrations.py` 可重复执行器
- [x] 新增 `scripts/migrate_postgres.py` CLI
- [x] 为 002、006–011 迁移追加 schema_migration 记录
- [x] 在全新测试库验证 001–011 全部成功、11 条版本记录齐全
- [x] 验证重复执行只 skip、不报错
- [x] 验证缺失版本记录的部分迁移库可补齐

## 3. 生产配置 preflight
- [x] 新增 `app/config/preflight.py`（errors/warnings、稳定 code）
- [x] `app/main.py` 对 production/prod 启动前执行并 fail-closed
- [x] 新增 `scripts/production_preflight.py` JSON CLI 与退出码
- [x] 单元测试覆盖安全基线通过、逐项拒绝、local 不受影响、脱敏

## 4. 真实 PG/pgvector 集成测试
- [x] 新增 `tests/integration/test_v5_2_postgres_readiness.py`（skipif 环境变量）
- [x] 测试迁移器和版本完整、重复执行幂等
- [x] 测试 PG+pgvector 后端健康状态与记忆/生成/视频最小主链路

## 5. 文档与验收记录
- [x] 更新 `migrations/README.md` 说明执行器与全部版本记录
- [x] 更新 `README.md` 的生产 preflight、PG 迁移/测试命令入口
- [x] 更新 `.env.example` 生产 profile 与基线说明（不新增密钥项）
- [x] 新增 `docs/v5-2-production-readiness.md` 记录真实补跑命令/结果与剩余限制
- [x] 更新 openspec 主规格（待 review 接受后）
- [x] 运行 `pytest -q`、`scripts/demo_flows.py`，并设置 `MEMORY_GATEWAY_TEST_POSTGRES_URL` 复跑 PG 测试

