import pytest


@pytest.fixture(autouse=True)
def fresh_agents():
    """
    Each club member is a module-level singleton that builds its model on first use.
    Reset them so one test's stand-in model never leaks into the next.
    """
    import club_members.member_one.agent as kai
    import club_members.member_three.agent as mack
    import club_members.member_two.agent as river

    def reset():
        for module in (river, kai, mack):
            agent = module.root_agent
            agent._is_fully_initialized = False
            agent._initialized_agent_delegate = None

    reset()
    yield
    reset()
