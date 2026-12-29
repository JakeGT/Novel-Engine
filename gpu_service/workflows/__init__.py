"""Versioned curated ComfyUI workflow catalog across 4 visual themes x 6 tasks (ADR-028)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

THEMES: dict[str, dict[str, str]] = {
    "anime-manga": {
        "checkpoint": "illustrious-xl-v1",
        "style_prefix": "clean line art, expressive cel shading, anime illustration",
        "negative": "photorealistic skin pores, blurry, lowres, watermark",
    },
    "western-animation": {
        "checkpoint": "sdxl-stylized-v1",
        "style_prefix": "stylized feature animation, crisp silhouettes, painterly lighting",
        "negative": "uncanny valley, harsh artifacts, blurry, watermark",
    },
    "realism": {
        "checkpoint": "flux-dev-v1",
        "style_prefix": "cinematic photograph, natural lighting, realistic textures",
        "negative": "cartoon, anime, distorted anatomy, watermark",
    },
    "painterly": {
        "checkpoint": "flux-dev-v1",
        "style_prefix": "oil painting brushwork, atmospheric light, traditional fine art",
        "negative": "plastic CGI sheen, oversharpened, text overlay, watermark",
    },
}

TASKS: tuple[str, ...] = (
    "portrait",
    "prop_sheet",
    "location_card",
    "scene_illustration",
    "scene_compose",
    "inpaint",
)

_TASK_DEFAULTS: dict[str, tuple[int, int, int]] = {
    # (width, height, steps)
    "portrait": (768, 1024, 24),
    "prop_sheet": (1024, 768, 24),
    "location_card": (1152, 768, 26),
    "scene_illustration": (1152, 768, 28),
    "scene_compose": (1280, 768, 30),
    "inpaint": (1024, 1024, 22),
}


class CompositionSlot(BaseModel):
    slot: str  # "left" | "right" | "background" | "global"
    entity_id: str | None = None
    lora_name: str | None = None
    lora_strength: float = Field(default=0.85, ge=0.0, le=1.5, allow_inf_nan=False)
    region: tuple[float, float, float, float] | None = None  # x, y, w, h in [0, 1]
    conditioning_mode: str = "lora"  # "lora" | "reference"


class WorkflowParams(BaseModel):
    theme_id: str
    task: str
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = Field(default="", max_length=2000)
    width: int = Field(default=1024, ge=64, le=2048)
    height: int = Field(default=1024, ge=64, le=2048)
    steps: int = Field(default=24, ge=1, le=80)
    cfg: float = Field(default=5.5, ge=1.0, le=20.0, allow_inf_nan=False)
    seed: int = Field(default=42, ge=0)
    checkpoint: str | None = None
    loras: list[dict[str, Any]] = Field(default_factory=list)
    composition_slots: list[CompositionSlot] = Field(default_factory=list)
    inpaint_region: tuple[float, float, float, float] | None = None
    denoise: float = Field(default=0.65, ge=0.05, le=1.0, allow_inf_nan=False)


def _validate_region(region: tuple[float, float, float, float]) -> None:
    import math

    x, y, w, h = region
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        raise ValueError("Region coordinates must be finite numbers.")
    if not (0.0 <= x < 1.0 and 0.0 <= y < 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0):
        raise ValueError("Region coordinates must be normalized fractions within [0, 1].")
    if x + w > 1.001 or y + h > 1.001:
        raise ValueError("Region box extends outside the image bounds.")


def build_workflow(params: WorkflowParams) -> dict[str, Any]:
    """Render a deterministic ComfyUI API-format graph dict for one curated theme + task."""
    if params.theme_id not in THEMES:
        raise ValueError(f"Unknown visual theme: {params.theme_id}")
    if params.task not in TASKS:
        raise ValueError(f"Unknown visual task: {params.task}")
    if params.width % 8 != 0 or params.height % 8 != 0:
        raise ValueError("Width and height must be multiples of 8.")
    for slot in params.composition_slots:
        if slot.region is not None:
            _validate_region(slot.region)
    if params.inpaint_region is not None:
        _validate_region(params.inpaint_region)

    theme = THEMES[params.theme_id]
    checkpoint = params.checkpoint or theme["checkpoint"]
    full_prompt = f"{theme['style_prefix']}, {params.prompt}".strip(", ")
    full_neg = ", ".join(p for p in (theme["negative"], params.negative_prompt) if p)

    graph: dict[str, Any] = {
        "meta": {
            "catalog_version": "1",
            "theme_id": params.theme_id,
            "task": params.task,
            "checkpoint": checkpoint,
        },
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": full_prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": full_neg, "clip": ["1", 1]}},
        "4": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": params.width, "height": params.height, "batch_size": 1},
        },
    }

    model_ref: list[Any] = ["1", 0]
    clip_ref: list[Any] = ["1", 1]
    next_id = 10
    for lora in params.loras[:4]:
        nid = str(next_id)
        next_id += 1
        graph[nid] = {
            "class_type": "LoraLoader",
            "inputs": {
                "model": model_ref,
                "clip": clip_ref,
                "lora_name": str(lora.get("name") or lora.get("id") or "adapter.safetensors"),
                "strength_model": float(lora.get("strength", 0.85)),
                "strength_clip": float(lora.get("strength", 0.85)),
            },
        }
        model_ref = [nid, 0]
        clip_ref = [nid, 1]

    graph["2"]["inputs"]["clip"] = clip_ref
    graph["3"]["inputs"]["clip"] = clip_ref

    pos_cond_ref: list[Any] = ["2", 0]
    if params.task == "scene_compose" and params.composition_slots:
        area_refs: list[list[Any]] = []
        for slot in params.composition_slots[:4]:
            if slot.region is None:
                continue
            nid = str(next_id)
            next_id += 1
            x, y, w, h = slot.region
            graph[nid] = {
                "class_type": "ConditioningSetAreaPercentage",
                "inputs": {
                    "conditioning": ["2", 0],
                    "width": round(w, 4),
                    "height": round(h, 4),
                    "x": round(x, 4),
                    "y": round(y, 4),
                    "strength": slot.lora_strength,
                },
            }
            area_refs.append([nid, 0])
        if area_refs:
            pos_cond_ref = area_refs[0]
            for extra_ref in area_refs[1:]:
                combine_id = str(next_id)
                next_id += 1
                graph[combine_id] = {
                    "class_type": "ConditioningCombine",
                    "inputs": {
                        "conditioning_1": pos_cond_ref,
                        "conditioning_2": extra_ref,
                    },
                }
                pos_cond_ref = [combine_id, 0]

    denoise = params.denoise if params.task == "inpaint" else 1.0
    if params.task == "inpaint" and params.inpaint_region is not None:
        graph["50"] = {
            "class_type": "SetLatentNoiseMaskRegion",
            "inputs": {
                "samples": ["4", 0],
                "region": list(params.inpaint_region),
            },
        }
        latent_ref = ["50", 0]
    else:
        latent_ref = ["4", 0]

    graph["5"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": model_ref,
            "positive": pos_cond_ref,
            "negative": ["3", 0],
            "latent_image": latent_ref,
            "seed": params.seed,
            "steps": params.steps,
            "cfg": params.cfg,
            "sampler_name": "euler",
            "scheduler": "normal",
            "denoise": denoise,
        },
    }
    graph["6"] = {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}}
    graph["7"] = {
        "class_type": "SaveImage",
        "inputs": {"images": ["6", 0], "filename_prefix": f"ne_{params.task}"},
    }
    return graph


def catalog_summary() -> dict[str, Any]:
    return {
        "themes": list(THEMES.keys()),
        "tasks": list(TASKS),
        "checkpoints": sorted({meta["checkpoint"] for meta in THEMES.values()}),
        "defaults": {
            task: {"width": w, "height": h, "steps": s}
            for task, (w, h, s) in _TASK_DEFAULTS.items()
        },
    }


__all__ = [
    "TASKS",
    "THEMES",
    "CompositionSlot",
    "WorkflowParams",
    "build_workflow",
    "catalog_summary",
]
