"""Unit tests for run_sql_task without a worker, Doris, or third-party packages."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError


RUNNER = Path(__file__).parents[1] / "dolphinscheduler" / "run_sql_task.py"
SECRET_SQL = "INSERT INTO orders SELECT 'sql-secret-password'"
SECRET_RESPONSE = "response-token-secret"
PASSWORD = "doris-password-secret"


def load_runner():
    """Load a fresh runner with only its two external imports stubbed."""
    class MySQLError(Exception):
        pass

    class OperationalError(MySQLError):
        pass

    class InterfaceError(MySQLError):
        pass

    pymysql = types.ModuleType("pymysql")
    pymysql.MySQLError = MySQLError
    pymysql.err = types.SimpleNamespace(OperationalError=OperationalError, InterfaceError=InterfaceError)
    pymysql.connect = Mock()
    pipeline = types.ModuleType("run_pipeline")
    pipeline.parse_mysql_jdbc = Mock(return_value=("doris", 9030, "warehouse"))
    pipeline.platform_request = Mock()
    name = "run_sql_task_test_subject"
    spec = importlib.util.spec_from_file_location(name, RUNNER)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"pymysql": pymysql, "run_pipeline": pipeline, name: module}):
        spec.loader.exec_module(module)
    return module, pymysql


class SqlTaskRunnerTest(unittest.TestCase):
    def setUp(self):
        self.runner, self.pymysql = load_runner()
        self.environment = patch.dict(os.environ, {
            "DORIS_WRITER_USER": "writer", "DORIS_WRITER_PASSWORD": PASSWORD,
            "DORIS_WRITER_JDBC_URL": "jdbc:mysql://doris:9030/warehouse",
        }, clear=False)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    @staticmethod
    def arguments():
        return ["--task-id", "8", "--version", "3", "--root-id", "1", "--graph-hash", "hash"]

    def successful_connection(self):
        connection = MagicMock()
        cursor = Mock()
        connection.cursor.return_value.__enter__.return_value = cursor
        self.pymysql.connect.return_value = connection
        return connection, cursor

    def test_success_claims_executes_and_finishes(self):
        connection, cursor = self.successful_connection()
        claim = {"runId": 17, "sql": SECRET_SQL, "targetTable": "orders"}
        self.runner.platform_request.side_effect = [(None, claim), (None, {})]

        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = self.runner.main(self.arguments())

        self.assertEqual(0, result)
        self.assertEqual("/internal/sql-tasks/8/claim", self.runner.platform_request.call_args_list[0].args[0])
        self.assertEqual(("/internal/sql-tasks/runs/17/finish", {"success": True}), self.runner.platform_request.call_args_list[1].args)
        self.assertEqual(["SET query_timeout=2700", "SET insert_timeout=2700", SECRET_SQL], [call.args[0] for call in cursor.execute.call_args_list])
        connection.close.assert_called_once_with()
        self.assertNotIn(SECRET_SQL, output.getvalue())

    def test_illegal_claim_sql_is_not_executed_or_leaked(self):
        illegal = "DROP TABLE orders; " + SECRET_RESPONSE
        self.runner.platform_request.side_effect = [(None, {"runId": 17, "sql": illegal, "targetTable": "orders"}), (None, {})]

        with contextlib.redirect_stderr(io.StringIO()) as error:
            result = self.runner.main(self.arguments())

        self.assertEqual(1, result)
        self.pymysql.connect.assert_not_called()
        self.assertEqual(("/internal/sql-tasks/runs/17/finish", {"success": False}), self.runner.platform_request.call_args_list[1].args)
        self.assert_safe(error.getvalue(), illegal)

    def test_finish_retries_callback(self):
        self.runner.platform_request.side_effect = [RuntimeError(SECRET_RESPONSE), RuntimeError("again"), (None, {})]
        with patch.object(self.runner.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertTrue(self.runner.finish(17, False))
        self.assertEqual(3, self.runner.platform_request.call_count)
        self.assertEqual([1, 2], [call.args[0] for call in sleep.call_args_list])
        self.assert_safe(error.getvalue())

    def test_claim_retries_busy_423_then_claims_own_run(self):
        busy = RuntimeError("busy")
        busy.__cause__ = HTTPError("http://platform/internal", 423, SECRET_RESPONSE, None, None)
        expected = (None, {"runId": 29, "sql": SECRET_SQL, "targetTable": "orders"})
        self.runner.platform_request.side_effect = [busy, expected]
        args = types.SimpleNamespace(task_id=8, version=3, root_id=1, graph_hash="new-hash")

        with patch.object(self.runner.time, "monotonic", side_effect=[100, 101]), patch.object(self.runner.time, "sleep") as sleep:
            self.assertEqual(expected, self.runner.claim_task(args))

        self.assertEqual(2, self.runner.platform_request.call_count)
        self.assertEqual(5, sleep.call_args.args[0])
        self.assertEqual("new-hash", self.runner.platform_request.call_args.args[1]["graphHash"])

    def test_workflow_claim_uses_workflow_id_without_legacy_root(self):
        args = types.SimpleNamespace(task_id=8, version=3, root_id=None, workflow_id=21, graph_hash="workflow-hash")
        expected = (None, {"runId": 29, "sql": SECRET_SQL, "targetTable": "orders"})
        self.runner.platform_request.return_value = expected

        self.assertEqual(expected, self.runner.claim_task(args))

        self.assertEqual("/internal/sql-tasks/8/claim", self.runner.platform_request.call_args.args[0])
        self.assertEqual({"version": 3, "workflowId": 21, "graphHash": "workflow-hash"},
                         self.runner.platform_request.call_args.args[1])

    def test_old_hash_409_exits_without_waiting_or_reusing_claim(self):
        old_hash = RuntimeError("conflict")
        old_hash.__cause__ = HTTPError("http://platform/internal", 409, SECRET_RESPONSE, None, None)
        self.runner.platform_request.side_effect = old_hash

        with patch.object(self.runner.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, self.runner.main(self.arguments()))

        self.assertEqual(1, self.runner.platform_request.call_count)
        sleep.assert_not_called()
        self.pymysql.connect.assert_not_called()
        self.assertIn('领取任务', error.getvalue())
        self.assertIn('HTTP 409', error.getvalue())
        self.assert_safe(error.getvalue())

    def test_network_uncertainty_for_2006_and_2013_keeps_lock(self):
        for code in (2006, 2013):
            with self.subTest(code=code):
                runner, pymysql = load_runner()
                connection = MagicMock()
                cursor = Mock()
                connection.cursor.return_value.__enter__.return_value = cursor
                cursor.execute.side_effect = [None, None, pymysql.err.OperationalError(code, PASSWORD)]
                pymysql.connect.return_value = connection
                runner.platform_request.return_value = (None, {"runId": 17, "sql": SECRET_SQL, "targetTable": "orders"})
                with contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(1, runner.main(self.arguments()))
                self.assertEqual(1, runner.platform_request.call_count)
                self.assertIn("outcome uncertain", error.getvalue())
                self.assert_safe(error.getvalue())

    def test_strict_mode_names_column_and_type_without_echoing_source_or_url(self):
        _, cursor = self.successful_connection()
        detail = ('errCode = 2, detailMessage = Insert has filtered data in strict mode. '
                  'Reason: column_name[id], null value for not null column, type=BIGINT. '
                  f'Src line: {SECRET_SQL}. url: http://internal/{PASSWORD}\n{SECRET_RESPONSE}')
        cursor.execute.side_effect = [None, None, self.pymysql.err.OperationalError(1105, detail)]
        self.runner.platform_request.side_effect = [(200, {'runId': 17, 'sql': SECRET_SQL, 'targetTable': 'orders'}), (200, {})]
        with contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(1, self.runner.main(self.arguments()))
        message = output.getvalue()
        for text in ('任务 8', '运行 17', '执行 SQL', 'Doris 1105', '字段 id', 'BIGINT', 'NULL', '类型转换'):
            self.assertIn(text, message)
        self.assertEqual(1, len(message.splitlines()))
        self.assert_safe(message, 'http://internal')
        self.assertEqual({'success': False}, self.runner.platform_request.call_args.args[1])

    def test_untrusted_error_fragments_are_never_echoed(self):
        for detail in ('column_name[bad-name], null value for not null column',
                       'Src line: column_name[private_value], null value for not null column',
                       'url: http://internal/column_name[private_value], null value for not null column',
                       '\ncolumn_name[private_value], null value for not null column'):
            message = self.runner.doris_hint(1105, 'Insert has filtered data in strict mode. ' + detail)
            self.assertNotIn('bad-name', message)
            self.assertNotIn('private_value', message)
        for code, detail, hint in [(1054, '', '字段不存在'), (1064, '', '语法错误'), (1136, '', '列数'),
                                   (1146, '', '表不存在'), (1406, '', '字节长度'), (1105, 'timeout', '超时'),
                                   (1105, 'Insert has filtered data in strict mode', '严格模式'), (9999, '', '审计日志')]:
            message = self.runner.doris_hint(code, detail + ' ' + SECRET_SQL)
            self.assertIn(hint, message)
            self.assert_safe(message)

    def test_connection_and_session_failures_are_distinguishable(self):
        for stage, code, hint in [('连接 Doris', 1045, '认证失败'), ('设置 Doris 会话', 1142, '权限')]:
            with self.subTest(stage=stage):
                runner, pymysql = load_runner()
                failure = pymysql.MySQLError(code, PASSWORD)
                connection = MagicMock()
                if code == 1045:
                    pymysql.connect.side_effect = failure
                else:
                    pymysql.connect.return_value = connection
                    connection.cursor.return_value.__enter__.return_value.execute.side_effect = failure
                runner.platform_request.side_effect = [(200, {'runId': 17, 'sql': SECRET_SQL, 'targetTable': 'orders'}), (200, {})]
                with contextlib.redirect_stderr(io.StringIO()) as output:
                    self.assertEqual(1, runner.main(self.arguments()))
                self.assertIn(stage, output.getvalue())
                self.assertIn(hint, output.getvalue())
                self.assert_safe(output.getvalue())

    def test_successful_sql_with_failed_callback_never_reports_sql_failure(self):
        self.successful_connection()
        failure = RuntimeError(SECRET_RESPONSE)
        failure.__cause__ = HTTPError('http://platform/internal', 503, PASSWORD, None, None)
        self.runner.platform_request.side_effect = [(200, {'runId': 17, 'sql': SECRET_SQL, 'targetTable': 'orders'}),
                                                    failure, failure, failure]
        with patch.object(self.runner.time, 'sleep'), contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertEqual(1, self.runner.main(self.arguments()))
        self.assertIn('SQL 已执行成功', output.getvalue())
        self.assertIn('HTTP 503', output.getvalue())
        self.assertNotIn('SQL 执行失败', output.getvalue())
        self.assert_safe(output.getvalue())

    def test_regular_sql_failure_finishes_false_without_leaking_details(self):
        connection = MagicMock()
        cursor = Mock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.execute.side_effect = [None, None, RuntimeError(SECRET_RESPONSE)]
        self.pymysql.connect.return_value = connection
        self.runner.platform_request.side_effect = [(None, {"runId": 17, "sql": SECRET_SQL, "targetTable": "orders"}), (None, {})]

        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(1, self.runner.main(self.arguments()))

        self.assertEqual(("/internal/sql-tasks/runs/17/finish", {"success": False}), self.runner.platform_request.call_args_list[1].args)
        self.assert_safe(error.getvalue())

    def assert_safe(self, message, extra=""):
        for secret in (SECRET_SQL, SECRET_RESPONSE, PASSWORD, extra):
            if secret:
                self.assertNotIn(secret, message)


if __name__ == "__main__":
    unittest.main()
