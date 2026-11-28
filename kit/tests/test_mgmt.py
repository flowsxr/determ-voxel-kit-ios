from kit.agent.mgmt import packet, set_secure_connections, set_advertising_interval


def test_packet_layout():
    assert packet(0x002D, 0, b"\x00") == bytes.fromhex("2d00" "0000" "0100" "00")


def test_secure_connections_off():
    assert set_secure_connections(0, False) == bytes.fromhex("2d00" "0000" "0100" "00")


def test_advertising_interval_100ms_sets_min_and_max():
    # opcode 0x004C, index 0, 10 bytes: type 0x000a len 2 value 160, type 0x000b len 2 value 160
    assert set_advertising_interval(0, 100) == bytes.fromhex("4c00" "0000" "0a00" "0a00" "02" "a000" "0b00" "02" "a000")
