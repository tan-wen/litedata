#!/usr/bin/env python3
"""Execute a versioned SQL node in a DolphinScheduler DAG. Credentials stay in worker configuration."""
import argparse
from contextlib import closing
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError

import pymysql
from run_pipeline import parse_mysql_jdbc, platform_request  # Also loads the root-only worker configuration.


HTTP_HINTS = {
    400: '请求参数不匹配，请检查任务定义、模型结构和运行器版本。',
    401: '身份验证失败，请管理员核对平台与调度器的内部凭证配置。',
    403: '平台拒绝访问，请管理员核对执行节点权限。',
    404: '未找到任务或运行记录，请检查任务状态和平台版本。',
    409: '任务版本、工作流定义或执行权已变化，请刷新画布并从当前定义重新提交。',
    423: '等待运行锁超时，请检查该节点是否仍有运行中的实例。',
}
DB_HINTS = {
    1044: '无权访问目标库，请检查写入账号的库权限。',
    1045: '数据库认证失败，请管理员核对写入账号配置。',
    1049: '目标数据库不存在，请检查仓库初始化状态。',
    1054: '字段不存在，请核对字段名、别名和物理表结构。',
    1064: 'SQL 语法错误，请检查 Doris 语法、关键字和括号。',
    1136: '写入列数不匹配，请核对 INSERT 列表和 SELECT 输出列。',
    1142: '表访问被拒绝，请检查源表读取和目标表写入权限。',
    1146: '表不存在，请核对表名并确认已物理建表。',
    1264: '数值超出目标字段范围，请核对精度和类型。',
    1366: '字段类型转换失败，请核对源值格式和目标类型。',
    1406: '字段内容过长，请检查目标列的字节长度。',
    2003: '无法连接 Doris，请检查 FE 的服务状态和 SQL 端口。',
}
CONNECTION_LOST = (2006, 2013, 2055)


def platform_hint(error):
    cause = error.__cause__ or error
    if isinstance(cause, HTTPError):
        hint = HTTP_HINTS.get(cause.code, '请检查平台服务状态及对应时段的服务日志。')
        return f'HTTP {cause.code}：{hint}'
    if isinstance(cause, (URLError, OSError)):
        return '平台请求超时或连接失败，请检查平台服务和调度器网络。'
    return '平台响应或配置异常，请检查执行节点配置及平台日志。'


def doris_hint(code, detail):
    # Only extract a bounded schema identifier and known type from the diagnostic header.
    # Source rows, SQL fragments and signed error URLs must never enter the task log.
    header = re.split(r'Src line:|\burl:|https?://|[\r\n]', detail[:2048], maxsplit=1, flags=re.I)[0].lower()
    column = re.search(r'\bcolumn_name\[([a-z_][a-z0-9_]{0,63})\],\s*(?:null value for not null column|[^,\n]{0,50}too long)', header, re.ASCII)
    field = f'字段 {column[1]}' if column and 'filtered data in strict mode' in header else '目标字段'
    if code == 1048 or 'null value for not null column' in header:
        kind = re.search(r'\btype\s*=\s*(bigint|int|smallint|tinyint|largeint|decimal|double|float|varchar|char|string|date|datetime|boolean)\b', header)
        dtype = f'（{kind[1].upper()}）' if kind else ''
        return f'{field}{dtype} 不允许 NULL，写入值为空或转换后为 NULL。请核对源列空值、字段顺序和类型转换。'
    if 'too long' in header or 'longer than' in header or 'exceeds schema length' in header:
        return f'{field} 内容过长，请核对数据字节长度与目标列长度。'
    if 'filtered data in strict mode' in header:
        return '严格模式拒绝不符合目标结构的数据，请检查空值、类型转换、字段长度和分区范围。'
    if 'cannot be resolved' in header or 'unknown column' in header or 'unknown field' in header:
        return DB_HINTS[1054]
    if 'unknown table' in header or 'table not found' in header or 'table does not exist' in header:
        return DB_HINTS[1146]
    if 'syntax error' in header or 'mismatched input' in header or 'no viable alternative' in header:
        return DB_HINTS[1064]
    if 'timeout' in header or 'timed out' in header:
        return '执行超时，请检查查询计划、数据量和 Doris 节点负载。'
    return DB_HINTS.get(code, '请按任务时间和错误码核对 Doris FE 审计日志。')


def validate(claim):
    sql = claim.get("sql", "")
    if not isinstance(sql, str) or not re.match(r"^INSERT\s+INTO\s+", sql, re.IGNORECASE) or ";" in sql:
        raise ValueError("invalid claimed SQL")
    target = claim.get("targetTable", "")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", target):
        raise ValueError("invalid claimed target")
    return sql


def connect():
    host, port, database = parse_mysql_jdbc(os.environ.get("DORIS_WRITER_JDBC_URL", "jdbc:mysql://doris:9030/warehouse"))
    if database != "warehouse":
        raise ValueError("SQL processing is restricted to warehouse")
    return pymysql.connect(host=host, port=port, database=database, user=os.environ["DORIS_WRITER_USER"],
                           password=os.environ["DORIS_WRITER_PASSWORD"], connect_timeout=10, read_timeout=2760,
                           write_timeout=30, autocommit=True, charset="utf8mb4")


def finish(run_id, success):
    for attempt in range(3):
        try:
            platform_request(f"/internal/sql-tasks/runs/{run_id}/finish", {"success": success})
            return True
        except Exception as error:
            if attempt < 2:
                time.sleep(2 ** attempt)
            else:
                outcome = 'SQL 已执行成功' if success else 'SQL 执行失败'
                print(f'数据加工回调失败 [运行 {run_id}] {outcome}，3 次上报均失败。{platform_hint(error)}'
                      '请先核对平台运行记录和运行锁，不要直接重跑。', file=sys.stderr)
    return False


def claim_task(args):
    # Separate workflows may share an upstream node. Wait for its mutex, then execute this chain's own run.
    deadline = time.monotonic() + 300
    while True:
        try:
            payload = {"version": args.version, "graphHash": args.graph_hash}
            if getattr(args, "workflow_id", None) is not None:
                payload["workflowId"] = args.workflow_id
            else:
                payload["rootId"] = args.root_id
            return platform_request(f"/internal/sql-tasks/{args.task_id}/claim", payload)
        except RuntimeError as error:
            cause = error.__cause__
            if not isinstance(cause, HTTPError) or cause.code != 423 or time.monotonic() >= deadline:
                raise
            time.sleep(5)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", type=int, required=True)
    parser.add_argument("--version", type=int, required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--root-id", type=int)  # Existing published definitions remain executable.
    scope.add_argument("--workflow-id", type=int)
    parser.add_argument("--graph-hash", required=True)
    args = parser.parse_args(argv)
    try:
        _, claim = claim_task(args)
        run_id = claim.get("runId")
        if type(run_id) is not int or run_id <= 0:
            raise ValueError("missing run id")
    except Exception as error:
        print(f'数据加工失败 [任务 {args.task_id} | 领取任务] {platform_hint(error)}', file=sys.stderr)
        return 1

    stage = '校验任务'
    try:
        sql = validate(claim)
        stage = '连接 Doris'
        with closing(connect()) as connection, connection.cursor() as cursor:
            stage = '设置 Doris 会话'
            cursor.execute("SET query_timeout=2700")
            cursor.execute("SET insert_timeout=2700")
            stage = '执行 SQL'
            cursor.execute(sql)
    except Exception as error:
        code = None
        if isinstance(error, pymysql.MySQLError) and error.args and type(error.args[0]) is int:
            code = error.args[0]
        uncertain = isinstance(error, (OSError, pymysql.err.InterfaceError)) or code in CONNECTION_LOST
        if uncertain:
            reason = '连接中断，执行结果不确定（outcome uncertain），已保留运行锁。请核对 Doris 写入结果后再处理。'
        elif code is not None:
            detail = error.args[1] if len(error.args) > 1 and isinstance(error.args[1], str) else ''
            reason = doris_hint(code, detail)
        elif stage == '校验任务':
            reason = '任务定义不合法，请检查目标表名和单条 INSERT INTO … SELECT 语句。'
        elif stage == '连接 Doris':
            reason = '连接配置异常，请检查写入账号、地址和 warehouse 库配置。'
        else:
            reason = '执行节点发生异常，请根据运行编号和时间核对调度器及 Doris 日志。'
        number = f' | Doris {code}' if code is not None else ''
        print(f'数据加工失败 [任务 {args.task_id} | 运行 {run_id} | {stage}{number}] {reason}', file=sys.stderr)
        if not uncertain:
            finish(run_id, False)
        return 1
    if not finish(run_id, True):
        return 1
    print(f"SQL task {args.task_id} run {run_id} completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
