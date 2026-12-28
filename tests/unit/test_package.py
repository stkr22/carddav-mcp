from importlib.metadata import entry_points


def test_the_command_is_installed():
    (command,) = entry_points(group="console_scripts", name="carddav-mcp")
    assert callable(command.load())
