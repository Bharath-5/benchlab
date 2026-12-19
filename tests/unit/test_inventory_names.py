import pytest

from benchlab import inventory
from benchlab.inventory import Host, safe_name


@pytest.mark.parametrize("name", ["../..", "a/b", "..", "-x", "a b", "x\\y", ""])
def test_unsafe_host_names_are_refused(name):
    # host names become results/<session>/<host>/ folders
    with pytest.raises(ValueError):
        Host(hostname=name, ip="10.0.0.1")


def test_a_bad_name_in_the_inventory_file_names_the_file(tmp_path):
    f = tmp_path / "hosts.yaml"
    f.write_text("hosts:\n- {hostname: ../x, ip: 10.0.0.1}\n")
    with pytest.raises(ValueError, match="hosts.yaml"):
        inventory.load(f)


@pytest.mark.parametrize("raw, out", [
    ("rpi", "rpi"), ("my pc", "my-pc"), ("../../etc", "etc"), ("a..b", "a-b"),
    ("fe80::1", "fe80-1"), ("", "host"), ("///", "host"),
])
def test_safe_name(raw, out):
    assert safe_name(raw) == out
