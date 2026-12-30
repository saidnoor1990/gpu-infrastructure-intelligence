from gii_diagnostics.inventory import Difference, Server, compare


def server(**changes):
    return {
        "n1": Server(
            **{
                "name": "n1",
                "customer": "Acme",
                "ip": "10.0.0.1",
                "gpus": 8,
                "ports": {},
                **changes,
            }
        )
    }


def test_same_on_both_sides():
    assert compare(server(), server(), set()) == ([], [])


def test_missing_gpu():
    assert compare(server(), server(gpus=7), set())[0] == [Difference("n1", "GPUs", "8", "7")]


def test_all_gpus_gone_is_zero_not_unknown():
    # The exporter answers but lists no GPU.
    assert compare(server(), server(gpus=None), set())[0][0].monitoring == "0"


def test_dead_exporter_is_unknown_not_missing_gpus():
    differences, unknown = compare(server(), server(gpus=None), {"n1"})
    assert differences == []
    assert "unknown" in unknown[0]


def test_server_on_one_side_only():
    assert compare(server(), {}, set())[0][0].monitoring == "not monitored"
    assert compare({}, server(), set())[0][0].inventory == "not recorded"


def test_retired_server():
    assert compare(server(status="offline"), {}, set()) == ([], [])
    found = compare(server(status="offline"), server(), set())[0]
    assert found == [Difference("n1", "server", "offline", "reporting")]


def test_wrong_customer_and_address():
    found = compare(server(), server(customer="Other", ip="10.0.0.9"), set())[0]
    assert [d.what for d in found] == ["customer", "IP address"]


def test_gaps_in_the_record_are_reported():
    differences, unknown = compare(server(ip=None, gpus=None), server(), set())
    assert differences == []
    assert len(unknown) == 2


def test_port_down_names_the_other_end():
    found = compare(server(ports={"p0": "to leaf-1"}), server(ports={"p0": "down"}), set())[0]
    assert found == [Difference("n1", "p0", "to leaf-1", "down")]


def test_port_on_one_side_only():
    a = compare(server(ports={"p0": "to leaf-1"}), server(), set())[0]
    b = compare(server(), server(ports={"p0": "up"}), set())[0]
    assert (a[0].monitoring, b[0].inventory) == ("not reporting", "not recorded")


def test_no_port_data_is_unknown():
    differences, unknown = compare(server(ports={"p0": "to leaf-1"}), server(ports=None), set())
    assert differences == []
    assert "network ports" in unknown[0]
