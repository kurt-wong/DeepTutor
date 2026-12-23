
from pathlib import Path

from deeptutor.multi_user.models import CurrentUser, UserScope
from deeptutor.multi_user.paths import user_context
from deeptutor.services.notebook_assets import store_notebook_asset
from deeptutor.services.path_service import get_path_service


def test_notebook_asset_store_uses_existing_output_route(tmp_path: Path) -> None:
    account_root = tmp_path / "acct"
    (account_root / "user").mkdir(parents=True)
    user = CurrentUser(
        id="u_test",
        username="test",
        role="user",
        scope=UserScope(kind="user", user_id="u_test", root=account_root.resolve()),
    )
    source = tmp_path / "source.jpg"
    source.write_bytes(b"\xff\xd8test-image-bytes")
    with user_context(user):
        url = store_notebook_asset(source)
        assert url is not None
        assert url.startswith("/files/outputs/workspace/notebook/assets/q_")
        assert url.endswith(".jpg?dt_workspace=")
        name = Path(url.split("?", 1)[0]).name
        resolved = get_path_service().resolve_public_output_path(
            f"workspace/notebook/assets/{name}"
        )
        assert resolved is not None
        assert resolved.read_bytes() == source.read_bytes()
        # Content-addressed: a second projection reuses the same URL/file.
        assert store_notebook_asset(source) == url
