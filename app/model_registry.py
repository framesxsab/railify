"""Immutable forecast model-registry transitions with explicit approval evidence."""

from __future__ import annotations

from app.data_contracts import ForecastModelRecord, ForecastModelRegistry


class ModelRegistryError(ValueError):
    pass


def validated_copy(
    registry: ForecastModelRegistry,
    update: dict[str, object],
) -> ForecastModelRegistry:
    return ForecastModelRegistry.model_validate(
        registry.model_copy(update=update).model_dump(mode="json")
    )


def next_patch(version: str) -> str:
    major, minor, patch = (int(value) for value in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def promote_model(
    registry: ForecastModelRegistry,
    *,
    model_id: str,
    approval_reference: str,
) -> ForecastModelRegistry:
    if not approval_reference.strip():
        raise ModelRegistryError("model promotion requires an approval reference")
    target = next((model for model in registry.models if model.model_id == model_id), None)
    if target is None:
        raise ModelRegistryError("model is not present in the registry")
    if target.status != "eligible":
        raise ModelRegistryError("only an eligible model can be promoted")

    models: list[ForecastModelRecord] = []
    for model in registry.models:
        if model.model_id == model_id:
            models.append(model.model_copy(update={"status": "active"}))
        elif model.model_id == registry.active_model_id:
            models.append(model.model_copy(update={"status": "retired"}))
        else:
            models.append(model)
    return validated_copy(
        registry,
        {
            "version": next_patch(registry.version),
            "active_model_id": model_id,
            "previous_model_id": registry.active_model_id,
            "approval_reference": approval_reference.strip(),
            "models": models,
        },
    )


def rollback_model(
    registry: ForecastModelRegistry,
    *,
    approval_reference: str,
) -> ForecastModelRegistry:
    if not approval_reference.strip():
        raise ModelRegistryError("model rollback requires an approval reference")
    if registry.active_model_id is None or registry.previous_model_id is None:
        raise ModelRegistryError("registry has no previous active model to restore")

    models: list[ForecastModelRecord] = []
    for model in registry.models:
        if model.model_id == registry.previous_model_id:
            models.append(model.model_copy(update={"status": "active"}))
        elif model.model_id == registry.active_model_id:
            models.append(model.model_copy(update={"status": "retired"}))
        else:
            models.append(model)
    return validated_copy(
        registry,
        {
            "version": next_patch(registry.version),
            "active_model_id": registry.previous_model_id,
            "previous_model_id": registry.active_model_id,
            "approval_reference": approval_reference.strip(),
            "models": models,
        },
    )
