import gc
import json
import os
import subprocess
import time

PROMPT = __PROMPT__
NEGATIVE = "blurry, low quality, distorted, watermark, text, static, jpeg artifacts, deformed"
FRAMES = __FRAMES__
STEPS = __STEPS__
SEED = __SEED__
OUT = "/kaggle/working"
T0 = time.time()
SUBMITTED = __SUBMITTED__
MAX_START = __MAX_START__


def mark(stage, **extra):
    with open(os.path.join(OUT, "progress.json"), "w") as f:
        json.dump({"stage": stage, "elapsed": round(time.time() - T0), **extra}, f)
    print("[openbot]", stage, extra, flush=True)


if T0 - SUBMITTED > MAX_START:
    mark("stale", waited=round(T0 - SUBMITTED))
    raise SystemExit(0)

mark("install")
subprocess.run("pip -q install -U 'diffusers>=0.33' transformers accelerate ftfy imageio imageio-ffmpeg sentencepiece",
               shell=True, check=True)
import torch
from diffusers import AutoencoderKLWan, WanPipeline
from diffusers.utils import export_to_video
from transformers import UMT5EncoderModel

assert torch.cuda.is_available(), "no_gpu"
gpu = torch.cuda.get_device_name(0)
mark("load", gpu=gpu)
MODEL = "Wan-AI/Wan2.1-T2V-1.3B-Diffusers"
enc_device = "cuda" if torch.cuda.get_device_capability(0) >= (7, 5) else "cpu"
enc = UMT5EncoderModel.from_pretrained(MODEL, subfolder="text_encoder", torch_dtype=torch.bfloat16,
                                       device_map=enc_device, low_cpu_mem_usage=True)
p0 = WanPipeline.from_pretrained(MODEL, text_encoder=enc, transformer=None, vae=None)
with torch.no_grad():
    pe, ne = p0.encode_prompt(prompt=PROMPT, negative_prompt=NEGATIVE, do_classifier_free_guidance=True,
                              device=enc_device)
pe, ne = pe.cpu(), ne.cpu()
del p0, enc
gc.collect()
torch.cuda.empty_cache()
vae = AutoencoderKLWan.from_pretrained(MODEL, subfolder="vae", torch_dtype=torch.float32)
pipe = WanPipeline.from_pretrained(MODEL, vae=vae, text_encoder=None, tokenizer=None,
                                   torch_dtype=torch.float16).to("cuda")
pipe.vae.enable_tiling()
mark("generate", step=0, steps=STEPS)


def on_step(p, i, t, kw):
    mark("generate", step=i + 1, steps=STEPS)
    return kw


frames = pipe(prompt_embeds=pe.to("cuda", torch.float16), negative_prompt_embeds=ne.to("cuda", torch.float16),
              height=480, width=832, num_frames=FRAMES, num_inference_steps=STEPS, guidance_scale=5.0,
              generator=torch.Generator("cpu").manual_seed(SEED), callback_on_step_end=on_step).frames[0]
export_to_video(frames, os.path.join(OUT, "src.mp4"), fps=16)
mark("done", gpu=gpu)
