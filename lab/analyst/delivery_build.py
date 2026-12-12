"""Publish and build only synthetic files, never the controller or its secrets."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

if __package__:
    from .project import create_delivery
    from .runtime import Lab, ROOT, execute, write
else:
    from project import create_delivery
    from runtime import Lab, ROOT, execute, write


def build(lab: Lab) -> None:
    git, auth = lab.git_environment()
    remote = lab.url("gitea") + "/shop/orders.git"
    with tempfile.TemporaryDirectory(dir=lab.path) as scratch:
        repo = Path(scratch) / "origin"
        refs = create_delivery(repo)
        if lab.data.get("refs", refs) != refs:
            raise ValueError("The delivery sources changed. Use a new --run ID.")
        lab.data["refs"] = refs
        lab.save()
        execute(["git", "push", remote, "main"], cwd=repo, env=auth)
        clean = Path(scratch) / "clean"
        execute(["git", "clone", "--template=", "--branch", "main", remote, str(clean)], env=auth)
        for tag in ("A", "B"):
            sha = refs[tag]
            execute(["git", "checkout", "--detach", sha], cwd=clean, env=git)
            if execute(["git", "rev-parse", "HEAD"], cwd=clean, env=git) != sha:
                raise RuntimeError("Unexpected revision in build tree")
            try:
                labels = json.loads(execute(["docker", "image", "inspect", "--format",
                                             "{{json .Config.Labels}}", lab.image(tag)]))
            except RuntimeError:
                labels = {}
            if (labels.get("sb.analyst") == lab.project and labels.get("org.opencontainers.image.revision") == sha):
                continue
            execute(["docker", "build", "--build-arg", "COMMIT_SHA=" + sha,
                     "--build-arg", "PYTHON_IMAGE=" + lab.data["images"]["PYTHON_IMAGE"],
                     "--label", "sb.analyst=" + lab.project, "--tag", lab.image(tag), "."], cwd=clean)


def seed_vault(lab: Lab) -> None:
    destination = lab.path / "vault"
    if destination.exists() or destination.is_symlink():
        lab.vault_path()
        return
    with tempfile.TemporaryDirectory(dir=lab.path) as temp:
        path = Path(temp) / "vault"
        execute([sys.executable, "-c", VAULT, str(path)], cwd=ROOT)
        write(path / ".delivery-lab.json", {"project": lab.project})
        path.rename(destination)


VAULT = """
from examples.analyst_vault import generate
from second_brain.core import api as core
from pathlib import Path
import sys
root = Path(sys.argv[1])
ids = generate(root)
core.create(root, "note", "Учебная доставка заказов", '''## Границы
Только delivery-lab, учебный Kubernetes и его собственные данные. Время UTC.
В шаблоне телеметрии environment=shop-lab. Сверяйте run_id, order_id и trace_id.
## Путь заказа
Master API проверяет магазин (shops) и товары (products). Ответ 202 означает приём в Redis Streams.
Сборка (assembly) читает очередь и запрашивает товары. Курьерка (courier) сохраняет выдачу в PostgreSQL.
Наличие записи о приёме само по себе не подтверждает выдачу. Повторять заказ с тем же идентификатором.
## Источники
metrics-lab — delivery-flow и shop-prom. logs-lab — shop-loki. traces-lab — shop-tempo.
Поток kube-state содержит периодические снимки числа реплик Deployment в начале интервалов нагрузки.
code-lab — shop/orders в этой Gitea. Версию берите из commit_sha конкретного сервиса.
При несовпадении приёма и выдачи сверьте когорту, HTTP-статусы, глубину очереди и поздние выдачи.
''', aliases=["environment/v1", "delivery-lab"], direction=ids["directions"]["it"])
"""
