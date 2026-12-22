from irc_server.session import SessionManager


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def make(clock):
    return SessionManager(
        clock=clock, session_seconds=600, warmup_seconds=300, cooldown_seconds=900
    )


def test_idle_then_launch_warms_up():
    c = Clock()
    s = make(c)
    assert s.status()["state"] == "idle"
    ok, _ = s.start()
    assert ok and s.status()["state"] == "warming"


def test_second_launch_blocked_while_warming_or_live():
    c = Clock()
    s = make(c)
    s.start()
    ok, msg = s.start()
    assert not ok and "already starting" in msg
    assert s.begin()
    ok, msg = s.start()
    assert not ok and "live" in msg


def test_begin_starts_the_ten_minute_clock_not_launch():
    c = Clock()
    s = make(c)
    s.start()
    c.now += 200  # cold start took 200s
    assert s.begin()
    st = s.status()
    assert st["state"] == "live" and st["seconds_left"] == 600


def test_live_expires_into_cooldown_then_idle():
    c = Clock()
    s = make(c)
    s.start()
    s.begin()
    c.now += 600
    assert s.status()["state"] == "cooldown"
    assert s.status()["seconds_left"] == 900
    c.now += 900
    assert s.status()["state"] == "idle"


def test_finish_is_idempotent_and_starts_cooldown():
    c = Clock()
    s = make(c)
    s.start()
    s.begin()
    c.now += 30
    s.finish()
    s.finish()
    st = s.status()
    assert st["state"] == "cooldown" and st["seconds_left"] == 900


def test_warmup_timeout_resets_without_cooldown():
    c = Clock()
    s = make(c)
    s.start()
    c.now += 301
    assert s.status()["state"] == "idle"
    assert s.start()[0]


def test_begin_rejected_when_not_warming():
    c = Clock()
    s = make(c)
    assert not s.begin()


def test_abort_clears_warming_without_cooldown():
    c = Clock()
    s = make(c)
    s.start()
    s.abort()
    assert s.status()["state"] == "idle"


def test_default_warmup_covers_cold_model_servers():
    from irc_server.session import WARMUP_SECONDS
    assert WARMUP_SECONDS >= 900
