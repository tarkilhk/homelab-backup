"""Cold cut of disposable Gitea 28.5.0 with SQLite and a separate registry volume."""

import base64
import json
from hashlib import sha256

from tests.integration.work_lab import Lab

GITEA = "sha256:619803f3608fee9d3689e7747343f09ca341230a0c32122740802609b097fa3d"
NGINX = "sha256:144b24fd704def7924df78fac0fc838b95c576bdf332d36884b285eca2a010ad"
PINS = (GITEA, NGINX)
_URL = "http://127.0.0.1:3000"
_READY = ("curl", "-fsS", _URL + "/api/healthz")
_REPO = "/api/v1/repos/drill/project"
_LFS = "/drill/project.git/info/lfs/objects/"
_REGISTRY = "/v2/drill/project"
_MEDIA = "application/vnd.oci.image.manifest.v1+json"
_KEYS = """
    sha256sum /data/ssh/ssh_host_*_key
    grep -E '^(LFS_JWT_SECRET|INTERNAL_TOKEN|SECRET_KEY|JWT_SECRET) =' /data/gitea/conf/app.ini |
        sort | sha256sum
"""


def _volumes(lab: Lab, site: str | None = None) -> tuple[str, tuple[str, ...]]:
    mounts = ("-v", lab.volume() + ":/data", "-v", lab.volume() + ":/data/gitea/packages")
    # The helper owns the loopback namespace and outlives the stopped writer.
    release = ("-v", site + ":/release") if site else ()
    helper = lab.run(GITEA, *mounts, *release, "--entrypoint", "sleep", command=("infinity",))
    return helper, mounts


def _login(lab: Lab, app: str, key: str) -> None:
    # Keep the client password off /data and out of command arguments.
    lab.exec(
        app,
        "sh",
        "-ec",
        "umask 077; cat > /tmp/.netrc",
        data=f"machine 127.0.0.1 login drill password {key}\n".encode(),
    )


def _request(lab: Lab, app: str, path: str, *args: str, data: bytes = b"") -> bytes:
    return lab.exec(
        app, "curl", "-fsS", "--netrc-file", "/tmp/.netrc", *args, _URL + path, data=data
    )


def _image(scope: str) -> tuple[bytes, bytes]:
    config = json.dumps(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {"Labels": {"fixture": scope}},
            "rootfs": {"type": "layers", "diff_ids": []},
        }
    ).encode()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": _MEDIA,
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": "sha256:" + sha256(config).hexdigest(),
                "size": len(config),
            },
            "layers": [],
        }
    ).encode()
    return config, manifest


def _lfs(scope: str) -> tuple[bytes, bytes]:
    content = b"\x00large file " + scope.encode()
    pointer = (
        "version https://git-lfs.github.com/spec/v1\n"
        f"oid sha256:{sha256(content).hexdigest()}\nsize {len(content)}\n"
    )
    return content, pointer.encode()


def capture(lab: Lab, scope: str, key: str) -> bytes:
    assert scope in ("gitea-docker", "gitea-nas")
    helper, mounts = _volumes(lab)
    app = lab.run(
        GITEA,
        *mounts,
        "-e",
        "GITEA__database__DB_TYPE=sqlite3",
        "-e",
        "GITEA__database__PATH=/data/gitea/gitea.db",
        "-e",
        "GITEA__security__INSTALL_LOCK=true",
        "-e",
        "GITEA__server__LFS_START_SERVER=true",
        "-e",
        "GITEA__server__ROOT_URL=" + _URL + "/",
    )
    lab.wait(app, *_READY, timeout=180)
    lab.exec(
        app,
        "sh",
        "-ec",
        """read -r password
        gitea --config /data/gitea/conf/app.ini admin user create --username drill \
            --password "$password" --email drill@example.invalid --must-change-password=false""",
        data=(key + "\n").encode(),
        user="1000:1000",
    )
    _login(lab, app, key)

    def post(path: str, **fields: object) -> bytes:
        return _request(lab, app, path, "--json", json.dumps(fields))

    post("/api/v1/user/repos", name="project", private=True, default_branch="main")
    content, pointer = _lfs(scope)
    binary = ("-H", "Content-Type: application/octet-stream", "--data-binary", "@-")
    upload = _LFS + sha256(content).hexdigest() + "/" + str(len(content))
    _request(lab, app, upload, "-X", "PUT", *binary, data=content)
    for name, value in (
        ("README.md", scope.encode()),
        ("work.bin", pointer),
        ("site/index.html", f"<title>{scope}</title>".encode()),
    ):
        post(_REPO + "/contents/" + name, content=base64.b64encode(value).decode(), message=scope)
    post(_REPO + "/issues", title="Private work", body=scope)
    release = json.loads(post(_REPO + "/releases", tag_name="v1.0.0", target_commitish="main"))
    _request(
        lab,
        app,
        _REPO + f"/releases/{release['id']}/assets",
        "-F",
        "attachment=@-;filename=asset.txt",
        data=scope.encode(),
    )
    config, manifest = _image(scope)
    upload = _REGISTRY + "/blobs/uploads/?digest=sha256:" + sha256(config).hexdigest()
    _request(lab, app, upload, *binary, data=config)
    _request(
        lab,
        app,
        _REGISTRY + "/manifests/v1",
        "-X",
        "PUT",
        "-H",
        "Content-Type: " + _MEDIA,
        "--data-binary",
        "@-",
        data=manifest,
    )

    lab.stop(app)
    lab.cut()
    lab.exec(helper, "sh", "-ec", f"({_KEYS}) > /identity")
    lab.exec(
        helper,
        "git",
        "-c",
        "safe.directory=/data/git/repositories/drill/project.git",
        "-C",
        "/data/git/repositories/drill/project.git",
        "bundle",
        "create",
        "/project.bundle",
        "--all",
    )
    return lab.exec(helper, "tar", "-C", "/", "-cf", "-", "data", "identity", "project.bundle")


def verify(lab: Lab, scope: str, key: str, payload: bytes) -> None:
    assert scope in ("gitea-docker", "gitea-nas")
    site = lab.volume()
    helper, mounts = _volumes(lab, site)
    lab.exec(helper, "tar", "-C", "/", "-xf", "-", data=payload)
    lab.exec(helper, "git", "clone", "/project.bundle", "/tmp/offline")
    assert lab.exec(helper, "cat", "/tmp/offline/README.md") == scope.encode()
    # Serve only the committed release from the standalone bundle, before Gitea starts.
    lab.exec(helper, "cp", "/tmp/offline/site/index.html", "/release/index.html")
    web = lab.run(NGINX, "-v", site + ":/usr/share/nginx/html:ro")
    lab.wait(helper, "curl", "-fsS", "http://127.0.0.1/")
    assert (
        lab.exec(helper, "curl", "-fsS", "http://127.0.0.1/") == f"<title>{scope}</title>".encode()
    )
    lab.stop(web)
    assert (
        lab.exec(
            helper,
            "sqlite3",
            "-readonly",
            "/data/gitea/gitea.db",
            "PRAGMA quick_check; SELECT count(*) FROM repository WHERE name='project' AND is_private=1;",
        )
        == b"ok\n1\n"
    )

    app = lab.run(GITEA, *mounts)
    lab.wait(app, *_READY)
    lab.restart(app)
    lab.wait(app, *_READY)
    assert lab.exec(app, "gitea", "-v").startswith(b"gitea version 28.5.0 ")
    lab.exec(helper, "sh", "-ec", f"({_KEYS}) | cmp - /identity")
    lab.exec(app, "test", "-x", "/data/git/repositories/drill/project.git/hooks/post-receive")
    issue = _REPO + "/issues/1"
    assert (
        lab.exec(app, "curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", _URL + issue) == b"404"
    )
    _login(lab, app, key)
    assert json.loads(_request(lab, app, issue))["body"] == scope
    lab.exec(app, "env", "HOME=/tmp", "git", "clone", _URL + "/drill/project.git", "/tmp/clone")
    assert lab.exec(app, "cat", "/tmp/clone/README.md") == scope.encode()
    content, pointer = _lfs(scope)
    assert lab.exec(app, "cat", "/tmp/clone/work.bin") == pointer
    assert _request(lab, app, _LFS + sha256(content).hexdigest()) == content
    asset = "/drill/project/releases/download/v1.0.0/asset.txt"
    assert _request(lab, app, asset) == scope.encode()
    config, manifest = _image(scope)
    path = _REGISTRY + "/manifests/sha256:" + sha256(manifest).hexdigest()
    assert _request(lab, app, path, "-H", "Accept: " + _MEDIA) == manifest
    blob = _REGISTRY + "/blobs/sha256:" + sha256(config).hexdigest()
    assert _request(lab, app, blob) == config
