"""Readable cohort and per-project scientific figures from derived results."""
from datetime import datetime
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from .plots import COLORS, save, stability_plot, radar
from .context import finite

INK = "#243d5a"
LABELS = {"OSS4SG": "OSS4SG reference", "conventional_OSS": "Conventional OSS", "predicted_OSS4SG": "Candidate", "unlabeled": "Unlabeled"}
SHORT = {"core_ratio": "Core contributor share", "one_time_ratio": "One-time contributor share", "active_ratio_90d": "Active in last 90 days",
         "gini_coefficient": "Commit Gini", "bus_factor": "Commit-based bus factor", "bus_factor_ratio": "Bus factor / contributors",
         "contributor_count": "Contributors", "commit_count": "Commits", "average_join_rate": "Join rate", "average_departure_rate": "Departure rate",
         "retention_ratio": "Retention ratio", "weekend_commit_share": "Weekend share"}
MAIN = ["core_ratio", "gini_coefficient", "bus_factor", "one_time_ratio", "active_ratio_90d", "contributor_count"]


def note(ax, text):
    ax.text(.5, .5, text, ha="center", va="center", transform=ax.transAxes, wrap=True, color="#667383")


def finish(fig, path):
    fig.tight_layout()
    save(fig, path)


def plot_survival(ax, fit, label, color, ci=False):
    rows = fit.get("curve", [])
    if not rows:
        return
    x = [r["weeks"] for r in rows]
    ax.step(x, [r["core_achievement_probability"] for r in rows], where="post", label=label, color=color, linewidth=1.8)
    if ci and "core_achievement_lower_95" in rows[0]:
        ax.fill_between(x, [r["core_achievement_lower_95"] for r in rows], [r["core_achievement_upper_95"] for r in rows], step="post", color=color, alpha=.12)
    ax.set(xlabel="Weeks since first commit", ylabel="Estimated probability of becoming core", ylim=(0, 1))


def stability_context(p, reference, path):
    points = [r for r in reference.get("stability_points", []) if r["repository"] != p["repository"]]
    threshold = reference["stability_thresholds"]
    fig, ax = plt.subplots(figsize=(8, 6))
    xs, ys = [threshold["join"] * 1.5], [threshold["leave"] * 1.5]
    for group in sorted({r["group"] for r in points}):
        rows = [r["stability"] for r in points if r["group"] == group]
        xy = [(r.get("average_join_rate"), r.get("average_departure_rate")) for r in rows]
        xy = [(x, y) for x, y in xy if finite(x) and finite(y)]
        if not xy:
            continue
        x, y = zip(*xy)
        xs.extend(x); ys.extend(y)
        color = COLORS.get(group, "#7b8792")
        ax.scatter(x, y, s=22, color=color, alpha=.4, label=f"{LABELS.get(group, group)} (n={len(xy)})")
        if len(xy) >= 2:
            x1, x3 = np.percentile(x, [25, 75]); y1, y3 = np.percentile(y, [25, 75])
            ax.add_patch(Rectangle((x1, y1), x3 - x1, y3 - y1, facecolor=color, edgecolor=color, alpha=.16))
            ax.scatter([np.median(x)], [np.median(y)], marker="+", color=color, s=100)
    x, y = p["stability"].get("average_join_rate"), p["stability"].get("average_departure_rate")
    if finite(x) and finite(y):
        xs.append(x); ys.append(y)
        ax.scatter([x], [y], s=240, marker="*", color=INK, edgecolor="white", linewidth=1.3, zorder=9, label="This project")
    else:
        note(ax, "This project's departure follow-up is insufficient")
    ax.axvline(threshold["join"], ls="--", color="#9098a0", lw=1)
    ax.axhline(threshold["leave"], ls="--", color="#9098a0", lw=1)
    ax.set(xlabel="Average join rate", ylabel="Average departure rate", xlim=(0, max(xs) * 1.12), ylim=(0, max(ys) * 1.12), title="Where this project sits in the reference")
    ax.legend(loc="best", fontsize=8)
    fig.text(.5, -.01, "Shaded rectangles = marginal Q1–Q3 ranges; crosses = medians. Descriptive ranges, not confidence regions.", ha="center", fontsize=8)
    finish(fig, path)


def lifecycle(projects, path, own=None):
    fig, axes = plt.subplots(1, 2 if own else 1, figsize=(11 if own else 8, 5))
    ax = axes[0] if own else axes
    stages = ("early", "middle", "late")
    groups = sorted({p["group"] for p in projects})
    drawn = False
    for index, group in enumerate(groups):
        first_label = True
        for i, stage in enumerate(stages):
            vals = [r.get("average_retention_ratio") for p in projects if p["group"] == group for r in p.get("lifecycle", p.get("stability", {}).get("lifecycle", [])) if r["stage"] == stage]
            vals = [v for v in vals if finite(v)]
            if not vals:
                continue
            drawn = True
            q1, med, q3 = np.percentile(vals, [25, 50, 75])
            x = i + (index - (len(groups) - 1) / 2) * .15
            color = COLORS.get(group, "#7b8792")
            ax.errorbar([x], [med], yerr=[[med - q1], [q3 - med]], fmt="o", capsize=5, color=color, label=LABELS.get(group, group) if first_label else None)
            first_label = False
            ax.annotate(f"n={len(vals)}", (x, med), xytext=(0, 9), textcoords="offset points", ha="center", fontsize=7, color=color)
    if own:
        vals = [next((r["average_retention_ratio"] for r in own["stability"].get("lifecycle", []) if r["stage"] == stage), None) for stage in stages]
        if any(finite(v) for v in vals):
            ax.plot(range(3), [v if finite(v) else np.nan for v in vals], "D--", color=INK, label="This project", zorder=8)
        else:
            ax.text(.5, .05, "Project lifecycle retention unavailable: seven-year eligibility/follow-up required", transform=ax.transAxes, ha="center", fontsize=7)
        maturity = own["reference_context"]["maturity"]
        age, bounds = maturity.get("age_days"), maturity.get("thresholds", {})
        phase_ax = axes[1]
        if bounds and finite(age) and maturity["status"] == "available":
            q1, q3 = bounds["early_max_days"] / 365.25, bounds["late_min_days"] / 365.25
            high = max(age / 365.25, q3, .01) * 1.15
            for start, end, label, color in [(0, q1, "Early", "#e3f0e8"), (q1, q3, "Middle", "#e5edf5"), (q3, high, "Late", "#fae7da")]:
                phase_ax.axvspan(start, end, color=color)
                phase_ax.text((start + end) / 2, .25, label, ha="center", fontsize=9)
            phase_ax.scatter([age / 365.25], [.5], marker="v", s=160, color=INK)
            phase_ax.text(age / 365.25, .65, "This project", ha="center", fontsize=9)
            phase_ax.set(xlim=(0, high), ylim=(0, 1), xlabel="Years since first observed commit", title="Reference-relative maturity", yticks=[])
            phase_ax.text(.5, .92, f"{LABELS.get(maturity['reference_group'], maturity['reference_group'])}; n={bounds['n']}", transform=phase_ax.transAxes, ha="center", fontsize=8)
        else:
            note(phase_ax, "Maturity needs at least two reference ages")
    if not drawn:
        note(ax, "No eligible lifecycle-stage values")
    ax.axhline(0, color="#adb6bf", lw=.8)
    ax.set(xticks=range(3), xticklabels=["Early\n0–25%", "Middle\n25–75%", "Late\n75–100%"], ylabel="(Join rate − departure rate) / their sum", ylim=(-1.15, 1.15), title="Retention across the observed lifecycle")
    if ax.get_legend_handles_labels()[0]:
        ax.legend(fontsize=8)
    finish(fig, path)


def project_figures(p, reference, folder):
    folder.mkdir(parents=True, exist_ok=True)
    lines = [(LABELS.get(g, g), {k: s["median"] for k, s in measures.items()}, COLORS.get(g, "#7b8792")) for g, measures in reference["groups"].items()]
    radar([(p["repository"], p["metrics"], INK)] + lines, reference, folder / "fingerprint", "Project fingerprint vs reference medians")
    stability_context(p, reference, folder / "stability-context")
    lifecycle([m for m in reference.get("members", []) if m["repository"] != p["repository"]], folder / "lifecycle", p)
    fig, axes = plt.subplots(2, 1, figsize=(9, 7))
    for category, row in p["stability"].get("annual_activity", {}).items():
        v = np.array(row["day_of_year_commit_counts"])
        axes[0].plot(range(1, 367), (v - v.min()) / (v.max() - v.min()) if v.max() > v.min() else np.zeros(366), label=category, lw=1)
    axes[0].set(title="Annual contribution pattern", ylabel="Independent min–max activity", xticks=[1, 61, 122, 183, 245, 306], xticklabels=["Jan", "Mar", "May", "Jul", "Sep", "Nov"])
    if axes[0].lines: axes[0].legend(fontsize=8)
    rows = [r for r in p["stability"].get("rolling_windows", []) if r["departure_rate"] is not None]
    if rows:
        dates = [datetime.fromisoformat(r["start"]) for r in rows]
        axes[1].plot(dates, [r["join_rate"] for r in rows], label="Join", color="#22685b")
        axes[1].plot(dates, [r["departure_rate"] for r in rows], label="Departure", color="#cc7147")
        axes[1].legend(fontsize=8)
    else: note(axes[1], "No mature joining/leaving windows")
    axes[1].set(title="Community turnover over time", ylabel="Rate")
    finish(fig, folder / "activity")
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.5))
    freq = p["contribution_distribution"]
    people, commits = p["metrics"]["contributor_count"], p["metrics"]["commit_count"]
    x, y, n, total = [0], [0], 0, 0
    for row in freq:
        n += row["contributors"]; total += row["commits"] * row["contributors"]
        x.append(n / people if people else 0); y.append(total / commits if commits else 0)
    axes[0].plot(x, y, color=INK, label="Observed commits")
    axes[0].plot([0, 1], [0, 1], ls="--", color="#aeb6bf", label="Equal contribution")
    axes[0].set(title="Contribution concentration", xlabel="Cumulative share of contributors", ylabel="Cumulative share of commits", xlim=(0, 1), ylim=(0, 1))
    axes[0].legend(fontsize=8)
    axes[1].bar(["Core", "One-time", "Active 90d"], [p["metrics"][k] for k in ("core_ratio", "one_time_ratio", "active_ratio_90d")], color=["#22685b", "#cc7147", "#537ba0"])
    axes[1].set(title="Community composition", ylabel="Share of contributors", ylim=(0, 1))
    finish(fig, folder / "community")
    fig, axes = plt.subplots(2, 1, figsize=(9, 7))
    rows = [r for r in p["community"]["weekly_transitions"] if r["eligible_week"]]
    if rows:
        axes[0].plot([datetime.fromisoformat(r["week_start"].replace("Z", "+00:00")) for r in rows], [r["transition_rate"] * 100 for r in rows], color=INK, lw=1)
    else: note(axes[0], "No eligible post-startup weeks")
    axes[0].set(title="Newcomer-to-core transitions", ylabel="New entrants / prior contributors (%)")
    for group, fit in reference.get("survival_curves", {}).items():
        plot_survival(axes[1], fit, LABELS.get(group, group), COLORS.get(group, "#7b8792"))
    plot_survival(axes[1], p["survival"], "This project (95% interval)", INK, True)
    if axes[1].lines: axes[1].legend(fontsize=8)
    else: note(axes[1], "No eligible contributors for survival analysis")
    axes[1].set_title("Time to first core achievement")
    finish(fig, folder / "newcomers")
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    m = p["metrics"]
    axes[0].barh(["Code", "Comments", "README"], [m["code_characters"], m["comment_character_count"], m["readme_character_count"]], color=[INK, "#22685b", "#cc7147"])
    axes[0].set(title="Current source snapshot", xlabel="Characters (measures may overlap)")
    categories = ["personal_or_anonymous", "academic", "nonpersonal_domain_proxy", "unknown"]
    categories_labels = ["Personal / anonymous", "Academic", "Other domain proxy", "Unknown"]
    axes[1].barh(categories_labels, [p["affiliation"]["counts"].get(k, 0) for k in categories], color=["#9aafbd", "#537ba0", "#cc7147", "#d4d8dc"])
    axes[1].set(title="Email-domain affiliation proxy", xlabel="Contributors; employment not verified")
    finish(fig, folder / "source-affiliation")


def cohort_figures(projects, reference, summary, output, model):
    folder = output / "figures"
    folder.mkdir(exist_ok=True)
    with plt.rc_context({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False, "axes.titlepad": 14}):
        lines = [(LABELS.get(g, g), {k: s["median"] for k, s in measures.items()}, COLORS.get(g, "#7b8792")) for g, measures in reference["groups"].items()]
        for g, measures in summary["groups"].items():
            if g not in reference["groups"] or measures != reference["groups"][g]:
                label = "Current input · " + LABELS.get(g, g) if g in reference["groups"] else LABELS.get(g, g)
                lines.append((label, {k: s["median"] for k, s in measures.items()}, INK if g in reference["groups"] else COLORS.get(g, "#7b8792")))
        radar(lines, reference, folder / "fingerprint-radar", "Community fingerprint · group medians")
        existing = {p["repository"] for p in projects}
        stability_plot(projects + [r for r in reference.get("stability_points", []) if r["repository"] not in existing], folder / "stability-quadrants", reference["stability_thresholds"], "Community stability · common thresholds")
        lifecycle(projects, folder / "lifecycle-retention")
        fig, ax = plt.subplots(figsize=(8, 5))
        from .cohort import km
        for group in sorted({p["group"] for p in projects}):
            fit = km([r for p in projects if p["group"] == group for r in p["community"]["survival_records"]])
            plot_survival(ax, fit, LABELS.get(group, group), COLORS.get(group, "#7b8792"), True)
        if ax.lines: ax.legend(fontsize=8)
        else: note(ax, "No eligible newcomer survival population")
        ax.set_title("Newcomer core achievement · 95% intervals")
        finish(fig, folder / "survival")
        fig, axes = plt.subplots(2, 3, figsize=(12, 7))
        group_names = sorted({p["group"] for p in projects})
        rng = np.random.default_rng(1)
        for ax, key in zip(axes.flat, MAIN):
            for i, group in enumerate(group_names):
                vals = [p["metrics"].get(key) for p in projects if p["group"] == group]
                vals = [v for v in vals if finite(v)]
                if vals:
                    ax.boxplot([vals], positions=[i], widths=.42, showfliers=False, patch_artist=True, boxprops={"facecolor": COLORS.get(group, "#7b8792"), "alpha": .25}, medianprops={"color": INK})
                    ax.scatter(i + rng.uniform(-.08, .08, len(vals)), vals, color=COLORS.get(group, "#7b8792"), s=15, alpha=.7)
            ax.set(title=SHORT[key], xticks=range(len(group_names)), xticklabels=[LABELS.get(g, g) for g in group_names])
            ax.set_ylim(bottom=0)
            ax.tick_params(axis="x", labelrotation=15, labelsize=7)
        finish(fig, folder / "metric-distributions")
        fig, ax = plt.subplots(figsize=(11, 5))
        for group, categories in reference.get("annual_activity", {}).items():
            for category, row in categories.items():
                v = np.array(row["day_of_year_commit_counts"])
                scaled = (v - v.min()) / (v.max() - v.min()) if v.max() > v.min() else np.zeros(366)
                ax.plot(range(1, 367), scaled, label=LABELS.get(group, group) + " · " + category, color=COLORS.get(group), ls="-" if category == "core" else "--", lw=1, alpha=.8)
        ax.set(title="Annual contribution patterns · core and casual", ylabel="Independent min–max activity", xticks=[1, 61, 122, 183, 245, 306], xticklabels=["Jan", "Mar", "May", "Jul", "Sep", "Nov"])
        if ax.lines: ax.legend(fontsize=8, ncol=2)
        finish(fig, folder / "annual-activity")
        keys = MAIN + ["average_join_rate", "average_departure_rate", "weekend_commit_share"]
        matrix = np.full((len(keys), len(keys)), np.nan)
        for i, a in enumerate(keys):
            for j, b in enumerate(keys):
                matches = [r for r in summary["spearman"] if {r["metric_a"], r["metric_b"]} == {a, b}]
                values = [p["metrics"].get(a) for p in projects if finite(p["metrics"].get(a))]
                if i == j and len(values) >= 3 and len(set(values)) >= 2: matrix[i, j] = 1
                elif matches: matrix[i, j] = matches[0]["rho"]
        fig, ax = plt.subplots(figsize=(9, 7))
        im = ax.imshow(np.ma.masked_invalid(matrix), cmap="RdBu_r", vmin=-1, vmax=1)
        ax.set(xticks=range(len(keys)), yticks=range(len(keys)), xticklabels=[SHORT[k] for k in keys], yticklabels=[SHORT[k] for k in keys], title="Metric relationships · Spearman correlation")
        ax.tick_params(axis="x", rotation=65, labelsize=8); ax.tick_params(axis="y", labelsize=8)
        for i in range(len(keys)):
            for j in range(len(keys)):
                if np.isfinite(matrix[i, j]): ax.text(j, i, f"{matrix[i,j]:.2f}", ha="center", va="center", fontsize=7, color="white" if abs(matrix[i,j]) > .65 else INK)
        fig.colorbar(im, ax=ax, shrink=.7, label="ρ; blank = not estimable")
        finish(fig, folder / "correlations")
        fig, ax = plt.subplots(figsize=(8, 4))
        coeff = model.get("coefficients", []) if model.get("status", "").startswith("available") else []
        coeff = [r for r in coeff if all(finite(r.get(k)) for k in ("exp(coef)", "exp(coef) lower 95%", "exp(coef) upper 95%"))]
        if coeff:
            for i, r in enumerate(coeff):
                value, low, high = r["exp(coef)"], r["exp(coef) lower 95%"], r["exp(coef) upper 95%"]
                ax.errorbar([value], [i], xerr=[[value-low], [high-value]], fmt="o", color=INK, capsize=4)
            ax.set_xscale("log"); ax.axvline(1, ls="--", color="#9098a0")
            ax.set(yticks=range(len(coeff)), yticklabels=[r["covariate"] for r in coeff], xlabel="Hazard ratio (log scale), 95% interval", title="Adjusted core achievement · Cox model")
        else:
            ax.set_axis_off(); note(ax, "Adjusted Cox model unavailable for this input cohort.\n" + model.get("reason", "Both groups and estimable covariates are required").split(":")[0])
        finish(fig, folder / "adjusted-survival")
        for p in projects:
            project_figures(p, reference, output / "projects" / p["key"] / "figures")
