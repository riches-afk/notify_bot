from unittest.mock import patch

patch.dict("sys.modules", dict.fromkeys(("nio", "peewee", "vodozemac", "aiohttp"))).start()

for operation in (
    "socket.create_connection",
    "socket.socket.connect",
    "socket.socket.connect_ex",
    "sqlite3.connect",
    "pathlib.Path.mkdir",
):
    patch(operation, side_effect=AssertionError("config check attempted I/O")).start()
