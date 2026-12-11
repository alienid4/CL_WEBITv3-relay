"""2.103.0：一般 AIX LPAR 開放納管；VIOS／IBM i 在目標機上擋（每個入口都擋得到）。NB 12-11 Q8MZT＋Antigravity 獨立審查。"""
import onboard_engine as o


def test_AIX腳本_建帳號前先擋VIOS與IBMi():
    t = o.build_aix_script("ssh-ed25519 AAAADEMO c", "10.99.0.1")
    g = t.index("/usr/ios/cli/ioscli")
    assert t.index('= "OS400"') > g
    assert g < t.index("mkuser"), "VIOS 擋關要在建帳號之前"
    assert "exit 5" in t[g:t.index("mkuser")]


def test_擋關只在AIX腳本():
    assert "/usr/ios/cli" not in o.build_script("linux", "ssh-ed25519 AAAADEMO c", "10.99.0.1")
