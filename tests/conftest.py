import os
from tempfile import TemporaryDirectory

directory = TemporaryDirectory(prefix="autoqa-tests-")
os.environ["AUTOQA_DEV_INLINE"] = "true"
os.environ["AUTOQA_DATABASE_URL"] = "sqlite:///" + directory.name.replace("\\", "/") + "/test.sqlite3"
os.environ["AUTOQA_EVIDENCE_DIR"] = directory.name
os.environ["AUTOQA_S3_BUCKET"] = ""
os.environ["AUTOQA_TARGETS"] = (
    '{"local":{"label":"QA","base_url":"http://127.0.0.1:8768","resource_group":"QA",'
    '"performance_enabled":true}}'
)


def pytest_sessionfinish():
    from autoqa.db import engine

    engine.dispose()
    directory.cleanup()
