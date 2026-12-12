import stage_notices

import pytest


@pytest.mark.parametrize("layout", ["stdlib", "prefix", "standalone"])
def test_python_license_layouts(tmp_path, layout):
    prefix, stdlib = tmp_path / "python", tmp_path / "python/Lib"
    stdlib.mkdir(parents=True)
    path = (
        stdlib / "LICENSE.txt"
        if layout == "stdlib"
        else prefix
        / ("LICENSE.cpython.txt" if layout == "standalone" else "LICENSE.txt")
    )
    path.write_text("Python license fixture")
    assert stage_notices.find_python_license(prefix, stdlib) == path
