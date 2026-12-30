#!/bin/sh
# 首次初始化创建受限运行角色；密码由私有环境传入，不能进入 Git。
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set=runtime_password="$QXB_RUNTIME_PASSWORD" <<'SQL'
CREATE ROLE qxb_runtime LOGIN PASSWORD :'runtime_password' NOSUPERUSER NOBYPASSRLS;
GRANT CONNECT ON DATABASE qxb TO qxb_runtime;
GRANT USAGE ON SCHEMA public TO qxb_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO qxb_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO qxb_runtime;
SQL
