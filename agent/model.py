"""Qwen2.5-3B + 4-bit QLoRA / LoRA model loader with GPU support and CPU fallback."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig

_LOCAL_QWEN = Path(__file__).resolve().parents[1] / "models/Qwen2.5-3B-Instruct"
BASE_MODEL_ID = str(_LOCAL_QWEN) if _LOCAL_QWEN.exists() else "Qwen/Qwen2.5-3B-Instruct"


def load_qwen_model(
    base_model_id: str = BASE_MODEL_ID,
    adapter_path: str | Path | None = None,
    use_4bit: bool = True,
    for_training: bool = False,
) -> tuple[Any, Any]:
    """Load Qwen2.5-3B-Instruct tokenizer and model (4-bit NF4 on CUDA, fp32/bf16 on CPU fallback)."""
    has_cuda = torch.cuda.is_available()
    if adapter_path and not all((Path(adapter_path) / name).is_file() for name in
                                ("adapter_config.json", "adapter_model.safetensors")):
        raise FileNotFoundError("Requested LoRA adapter is incomplete")
    tokenizer = AutoTokenizer.from_pretrained(base_model_id, trust_remote_code=False, local_files_only=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    if for_training:
        tokenizer.padding_side = "right"
    else:
        tokenizer.padding_side = "left"

    kwargs: dict[str, Any] = {"trust_remote_code": False, "local_files_only": True}
    if has_cuda and use_4bit:
        kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16,
        )
        kwargs["device_map"] = "auto"
    elif has_cuda:
        kwargs["torch_dtype"] = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        kwargs["device_map"] = "auto"
    else:
        kwargs["torch_dtype"] = torch.float32
        kwargs["device_map"] = {"": "cpu"}

    model = AutoModelForCausalLM.from_pretrained(base_model_id, **kwargs)
    if for_training and has_cuda and use_4bit:
        from peft import prepare_model_for_kbit_training

        model = prepare_model_for_kbit_training(
            model,
            use_gradient_checkpointing=True,
            gradient_checkpointing_kwargs={"use_reentrant": False},
        )
    if adapter_path:
        model = PeftModel.from_pretrained(model, str(adapter_path), is_trainable=for_training, local_files_only=True)
    if not for_training:
        model.eval()
    return model, tokenizer
