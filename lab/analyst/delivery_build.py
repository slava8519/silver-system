"""Publish and build only synthetic files, never the controller or its secrets."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from .project import create_delivery
    from .runtime import ROOT, Lab, execute, write
else:
    from project import create_delivery
    from runtime import ROOT, Lab, execute, write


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
    dashboard = json.loads((Path(__file__).parent / "telemetry/delivery.json").read_bytes())
    if (dashboard["uid"] != "delivery-flow" or not dashboard["panels"]
            or not any(panel.get("datasource", {}).get("uid") == "shop-prom" for panel in dashboard["panels"])):
        raise ValueError("Check the training dashboard before marking the resource current")
    with tempfile.TemporaryDirectory(dir=lab.path) as temp:
        path = Path(temp) / "vault"
        execute([sys.executable, "-c", VAULT, str(path)], cwd=ROOT)
        write(path / ".delivery-lab.json", {"project": lab.project})
        path.rename(destination)


VAULT = """
from datetime import datetime, timezone
from examples.analyst_vault import generate
from second_brain.core import api as core
from pathlib import Path
import sys
root = Path(sys.argv[1])
ids = generate(root)
checked = datetime.now(timezone.utc).date().isoformat()
core.create(root, "note", "Учебная доставка заказов", f'''## Назначение
Сопоставить приём заказов, сборку и выдачу в учебном магазине.
## Границы
Только delivery-lab, учебный Kubernetes и его собственные данные. Время UTC.
В шаблоне телеметрии environment=shop-lab. Сверяйте run_id, order_id и trace_id.
## Объекты
Master API проверяет магазин (shops) и товары (products). Ответ 202 означает приём в Redis Streams.
Сборка (assembly) читает очередь и запрашивает товары. Курьерка (courier) сохраняет выдачу в PostgreSQL.
Наличие записи о приёме само по себе не подтверждает выдачу.
## Источники
- mcp: metrics-lab — графики доставки в Grafana Shop.
- context: metrics-lab | Grafana Shop | dashboard:orders-latency | retired | - | Прежний график оформления заказов
- context: metrics-lab | Grafana Preview | dashboard:delivery-preview | candidate | - | Непроверенный пример другого инстанса
- context: metrics-lab | Grafana Shop | dashboard:delivery-flow | current | {checked} | Окна заказов и глубина очереди, shop-prom
- mcp: logs-lab — журналы в shop-loki.
- context: logs-lab | shop-loki | stream:assembly | candidate | - | Сборка по environment, run_id, service. Связь через trace_id и order_id.
- context: logs-lab | shop-loki | stream:kube-state | candidate | - | Снимки готовности Deployment в namespace delivery.
- mcp: traces-lab — трассы в shop-tempo.
- context: traces-lab | shop-tempo | service:assembly | candidate | - | Операция orders consume, родительские связи и commit_sha в атрибутах.
- mcp: code-lab — репозиторий shop/orders в учебной Gitea.
- context: code-lab | Gitea Shop | repo:shop/orders | candidate | - | Модуль assembly.py на полном SHA из поля commit_sha сборки.
## Сопоставление
Поток kube-state содержит периодические снимки числа реплик Deployment в начале интервалов нагрузки.
Версию берите из commit_sha конкретного сервиса.
При несовпадении приёма и выдачи сверьте когорту, HTTP-статусы, глубину очереди и поздние выдачи.
## Связи и проверка
На дату проверки в UTC сверены UID и источник данных в файле учебного дашборда. Перед чтением метрик нужна живая сверка панелей.
''', aliases=["environment/v1", "delivery-lab"], direction=ids["directions"]["it"])
"""
