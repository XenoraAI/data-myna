"""A source stays with the model it is set to. When that is a local model, or one whose provider is not connected any
more, nothing about the source goes to another provider before the person agrees."""
from domain.models import DataSource
from llm import providers
from llm.client import llm_config_id


def choose(chosen: list[DataSource], send_to: dict | None) -> tuple[str | None, dict | None]:
    """(the model for a question about these sources, or what to ask the person first).
    send_to: {provider, sources}, what the person agreed to in this chat."""
    default = providers.default_model()
    refs = {ds.id: llm_config_id(ds.settings) or default or "" for ds in chosen}
    first = refs[chosen[0].id]
    local = [ds for ds in chosen if providers.is_local(refs[ds.id])]
    # The first source's model answers. One that is gone leaves the question to another provider.
    lost = [chosen[0]] if default and not providers.is_local(first) and not providers.usable(first) else []
    if not local and not lost:
        return first or None, None
    in_order = [first, providers.cloud_model()] if providers.is_local(first) else [first, default, providers.cloud_model()]
    model = next((m for m in in_order if m and providers.usable(m)), None)
    mine = next((refs[ds.id] for ds in local if providers.usable(refs[ds.id])), None) or providers.local_model()
    if model is None and mine is None:
        raise providers.ModelGone(refs[(lost or local)[0].id], (lost or local)[0].name)
    if model is None or providers.is_local(model):
        mine, model = model or mine, None
        if not lost:
            return mine, None
    to, about = send_to or {}, [ds for ds in chosen if ds in local or ds in lost]
    agreed = {ds.id for ds in about} <= set(to.get("sources") or [])
    if to.get("provider") == "custom" and mine and (agreed or not lost):
        return mine, None
    if model and to.get("provider") == model.split("/", 1)[0] and agreed:
        return model, None
    return None, {"localOnly": [{"id": ds.id, "name": ds.name, "model": providers.describe(refs[ds.id]), "gone": not providers.usable(refs[ds.id])} for ds in about],
                  "localModel": mine, "cloud": model and {"provider": model.split("/", 1)[0], "name": providers.provider_name(model), "model": model}}


def own_model(name: str, settings: dict | None) -> str | None:
    """The model of a source, for AI help outside a chat, where nobody can be asked."""
    ref = llm_config_id(settings) or providers.default_model()
    if ref and not providers.usable(ref):
        raise providers.ModelGone(ref, name)
    return ref
