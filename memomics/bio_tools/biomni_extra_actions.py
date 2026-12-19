# -*- coding: utf-8 -*-
"""Biomni 来源技能中未随 vendored v0.0.8 源码提供的动作的真实实现。

create_registration_visualization：给固定图像/浮动图像/配准后图像生成对比图、
叠加图、差值图、指标柱状图与 metrics.json。输入支持 nibabel 可读的 NIfTI（.nii/.nii.gz）。
依赖 nibabel/matplotlib/numpy 由 biomni_actions 运行时按需检查并安装。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import nibabel as nib
import numpy as np


def _load_2d(path: str) -> np.ndarray:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"图像文件不存在：{path}")
    img = nib.load(str(p))
    arr = np.asanyarray(img.dataobj).astype(np.float32)
    while arr.ndim > 2:
        if arr.ndim == 4:
            arr = arr[..., 0]
        else:
            arr = arr[:, :, arr.shape[2] // 2]
    if arr.ndim != 2:
        raise ValueError(f"图像无法降为 2D：{path} shape={arr.shape}")
    if not np.all(np.isfinite(arr)):
        arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    return arr


def _fit_shape(arr: np.ndarray, target_shape: tuple[int, int]) -> np.ndarray:
    if arr.shape == target_shape:
        return arr
    idx = [
        np.clip((np.arange(n) * arr.shape[i] / max(1, n)).astype(int), 0, arr.shape[i] - 1)
        for i, n in enumerate(target_shape)
    ]
    return arr[np.ix_(*idx)]


def _display(arr: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(arr, [1.0, 99.0]) if arr.size else (0.0, 1.0)
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        out = np.zeros_like(arr, dtype=np.float32)
        return out
    return np.clip((arr - lo) / (hi - lo), 0.0, 1.0)


def _ncc(a: np.ndarray, b: np.ndarray) -> float:
    aa = a - a.mean()
    bb = b - b.mean()
    denom = float(np.sqrt((aa * aa).sum() * (bb * bb).sum()))
    return float((aa * bb).sum() / denom) if denom > 1e-12 else 1.0


def _mutual_information(a: np.ndarray, b: np.ndarray, bins: int = 32) -> float:
    hist2d, _, _ = np.histogram2d(a.ravel(), b.ravel(), bins=bins)
    total = float(hist2d.sum())
    if total <= 0:
        return 0.0
    pxy = hist2d / total
    px = pxy.sum(axis=1, keepdims=True)
    py = pxy.sum(axis=0, keepdims=True)
    nz = pxy > 0
    mi = float((pxy[nz] * np.log(pxy[nz] / (px @ py)[nz])).sum())
    return max(0.0, mi)


def _metrics(fixed: np.ndarray, other: np.ndarray) -> dict[str, float]:
    diff = other - fixed
    mse = float(np.mean(diff * diff))
    return {
        "mae": float(np.mean(np.abs(diff))),
        "mse": mse,
        "rmse": float(np.sqrt(mse)),
        "ncc": _ncc(fixed, other),
        "mutual_information": _mutual_information(fixed, other),
    }


def create_registration_visualization(
    fixed_image_path,
    moving_image_path,
    registered_image_path,
    output_dir,
    prefix="registration",
):
    """Create visualization plots for registration results.

    Generates comparison, difference, overlay, metric charts and a metrics JSON file.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = "".join(ch for ch in str(prefix or "registration") if ch.isalnum() or ch in ("_", "-")) or "registration"
    fixed = _load_2d(str(fixed_image_path))
    moving = _fit_shape(_load_2d(str(moving_image_path)), fixed.shape)
    registered = _fit_shape(_load_2d(str(registered_image_path)), fixed.shape)

    moving_metrics = _metrics(fixed, moving)
    registered_metrics = _metrics(fixed, registered)
    files: list[str] = []

    # 1) comparison panels
    fig, axes = plt.subplots(1, 4, figsize=(16, 4.2))
    panels = [
        ("Fixed", _display(fixed), "gray"),
        ("Moving", _display(moving), "gray"),
        ("Registered", _display(registered), "gray"),
        ("|Fixed - Registered|", np.abs(registered - fixed), "magma"),
    ]
    for ax, (title, data, cmap) in zip(axes, panels):
        im = ax.imshow(data, cmap=cmap)
        ax.set_title(title)
        ax.axis("off")
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    fig.suptitle(f"Registration comparison: {prefix}")
    fig.tight_layout()
    p = out_dir / f"{prefix}_comparison.png"
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    files.append(str(p))

    # 2) overlay (fixed → green, registered → magenta)
    rgb = np.dstack([_display(registered), _display(fixed), _display(registered)])
    fig, ax = plt.subplots(figsize=(5.2, 5.0))
    ax.imshow(rgb)
    ax.set_title(f"Overlay: fixed (green) / registered (magenta)\n{prefix}")
    ax.axis("off")
    p = out_dir / f"{prefix}_overlay.png"
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    files.append(str(p))

    # 3) absolute difference
    fig, ax = plt.subplots(figsize=(5.4, 4.8))
    diff_img = np.abs(registered - fixed)
    im = ax.imshow(diff_img, cmap="inferno")
    ax.set_title(f"Absolute difference: {prefix}")
    ax.axis("off")
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    p = out_dir / f"{prefix}_difference.png"
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    files.append(str(p))

    # 4) metric chart
    fig, axes = plt.subplots(1, 2, figsize=(9.2, 4.0))
    names = ["NCC", "Mutual Information"]
    before = [moving_metrics["ncc"], moving_metrics["mutual_information"]]
    after = [registered_metrics["ncc"], registered_metrics["mutual_information"]]
    x = np.arange(len(names))
    w = 0.36
    axes[0].bar(x - w / 2, before, w, label="Moving", color="#8c96a8")
    axes[0].bar(x + w / 2, after, w, label="Registered", color="#2b8cbe")
    axes[0].set_xticks(x, names)
    axes[0].set_title("Similarity metrics (higher is better)")
    axes[0].legend(fontsize=8)
    axes[1].bar(["MAE", "RMSE"], [moving_metrics["mae"], moving_metrics["rmse"]],
                color="#8c96a8", alpha=0.65, label="Moving")
    axes[1].bar(["MAE", "RMSE"], [registered_metrics["mae"], registered_metrics["rmse"]],
                color="#2b8cbe", alpha=0.85, label="Registered")
    axes[1].set_title("Difference metrics (lower is better)")
    axes[1].legend(fontsize=8)
    fig.suptitle(f"Registration metrics: {prefix}")
    fig.tight_layout()
    p = out_dir / f"{prefix}_metrics.png"
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    files.append(str(p))

    payload = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "prefix": prefix,
        "fixed_image_path": str(fixed_image_path),
        "moving_image_path": str(moving_image_path),
        "registered_image_path": str(registered_image_path),
        "shape": list(fixed.shape),
        "moving": moving_metrics,
        "registered": registered_metrics,
    }
    metrics_path = out_dir / f"{prefix}_metrics.json"
    with open(metrics_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    files.append(str(metrics_path))

    log = (
        f"# Registration Visualization\n"
        f"- prefix: {prefix}\n- shape: {fixed.shape[0]}x{fixed.shape[1]}\n"
        f"- NCC moving={moving_metrics['ncc']:.4f} -> registered={registered_metrics['ncc']:.4f}\n"
        f"- RMSE moving={moving_metrics['rmse']:.4f} -> registered={registered_metrics['rmse']:.4f}\n"
        f"- files: {len(files)}\n"
    )
    return {"research_log": log, "files": files, "metrics": payload}


__all__ = ["create_registration_visualization"]
