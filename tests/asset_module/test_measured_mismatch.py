

def test_U26_實測只寫大類同平台不算不符():
    import measured_mismatch as M
    assert M.os_mismatch("windows", "Windows Server 2019") is False
    assert M.os_mismatch("linux", "Windows Server 2019") is True
