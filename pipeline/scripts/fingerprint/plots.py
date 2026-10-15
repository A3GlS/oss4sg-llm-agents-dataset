"""Scientific figures and a local project-results website."""
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from .cohort import normalize

COLORS = {"OSS4SG": "#22685b", "conventional_OSS": "#cc7147", "predicted_OSS4SG": "#5f5ba3", "unlabeled": "#60748a"}


def save(fig, path):
    fig.savefig(path.with_suffix(".svg"), bbox_inches="tight")
    fig.savefig(path.with_suffix(".png"), bbox_inches="tight", dpi=150)
    plt.close(fig)


def radar(lines, reference, path, title):
    angles = np.linspace(0, 2 * np.pi, len(reference["axes"]), endpoint=False).tolist()
    fig, ax = plt.subplots(figsize=(7, 6), subplot_kw={"polar": True})
    ax.set_theta_offset(np.pi / 2)
    ax.set_theta_direction(-1)
    for label, metrics, color in lines:
        vals = normalize(metrics, reference)
        if any(v is None for v in vals):
            continue
        ax.plot(angles + angles[:1], vals + vals[:1], label=label, color=color, linewidth=2)
        ax.fill(angles + angles[:1], vals + vals[:1], color=color, alpha=0.07)
    ax.set_xticks(angles, [a["label"] for a in reference["axes"]], fontsize=9)
    ax.set_ylim(0, 1)
    ax.set_title(title, pad=30)
    ax.legend(loc="upper right", bbox_to_anchor=(1.4, 1.15), fontsize=8)
    fig.text(0.5, 0.02, "Common reference percentile scale; actual values are in the tables.", ha="center", fontsize=8)
    save(fig, path)


def stability_plot(projects, path, thresholds, title):
    fig, ax = plt.subplots(figsize=(8, 6))
    for group in sorted({p["group"] for p in projects}):
        rows = [p for p in projects if p["group"] == group and p["stability"].get("average_join_rate") is not None
                and p["stability"].get("average_departure_rate") is not None]
        x = [p["stability"]["average_join_rate"] for p in rows]
        y = [p["stability"]["average_departure_rate"] for p in rows]
        color = COLORS.get(group, "#60748a")
        ax.scatter(x, y, color=color, label=group, s=60, alpha=0.8)
        # Match the original density representation only when the sample supports a KDE.
        if len(rows) >= 3:
            from scipy.stats import gaussian_kde
            try:
                kde = gaussian_kde(np.array([x, y]))
                xx, yy = np.mgrid[0:max(x + [thresholds["join"]]) * 1.15:70j,
                                 0:max(y + [thresholds["leave"]]) * 1.15:70j]
                zz = kde(np.vstack([xx.ravel(), yy.ravel()])).reshape(xx.shape)
                ax.contour(xx, yy, zz, colors=[color], alpha=0.4, levels=4)
            except (ValueError, np.linalg.LinAlgError):
                pass
    ax.axvline(thresholds["join"], linestyle="--", color="#777")
    ax.axhline(thresholds["leave"], linestyle="--", color="#777")
    ax.set(xlabel="Average join rate", ylabel="Average departure rate", title=title)
    xmax = max(ax.get_xlim()[1], thresholds["join"] * 1.5)
    ymax = max(ax.get_ylim()[1], thresholds["leave"] * 1.5)
    ax.set_xlim(0, xmax)
    ax.set_ylim(0, ymax)
    for text, x, y in [("Stable", thresholds["join"] / 2, thresholds["leave"] / 2),
                       ("Attractive", (thresholds["join"] + xmax) / 2, thresholds["leave"] / 2),
                       ("Unattractive", thresholds["join"] / 2, (thresholds["leave"] + ymax) / 2),
                       ("Unstable", (thresholds["join"] + xmax) / 2, (thresholds["leave"] + ymax) / 2)]:
        ax.text(x, y, text, ha="center", fontsize=10, color="#666", alpha=0.8)
    ax.legend()
    save(fig, path)


def render(projects, reference, summary, output, thresholds):
    from .dashboard import render as render_dashboard
    render_dashboard(projects, reference, summary, output, thresholds)
