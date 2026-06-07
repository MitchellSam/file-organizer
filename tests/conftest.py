import pytest
from pathlib import Path


@pytest.fixture
def tmp_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Isolated from tmp_path so scanning tmp_path never picks up DB sidecar files.
    return tmp_path_factory.mktemp("db") / "test.db"


@pytest.fixture
def sample_dir(tmp_path: Path) -> Path:
    """Two exact-duplicate pairs and one unique file across photos/ and docs/."""
    src = tmp_path / "src"
    (src / "photos").mkdir(parents=True)
    (src / "docs").mkdir(parents=True)

    (src / "photos" / "vacation.jpg").write_bytes(b"jpeg content AAA")
    (src / "photos" / "vacation_copy.jpg").write_bytes(b"jpeg content AAA")  # exact dupe
    (src / "photos" / "other.jpg").write_bytes(b"jpeg content BBB")          # unique
    (src / "docs" / "report.pdf").write_bytes(b"pdf content here CCCC")
    (src / "docs" / "report_backup.pdf").write_bytes(b"pdf content here CCCC")  # exact dupe

    return src
