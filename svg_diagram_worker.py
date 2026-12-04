"""
SVG Diagram Worker — pre-injects all helper functions so LLM code never fails on missing names.
"""
import sys, io, base64, re, traceback, json


def execute_diagram_code(code_text: str) -> dict:
    match = re.search(r'```python(.*?)```', code_text, re.DOTALL)
    code_clean = match.group(1).strip() if match else code_text.strip()
    code_clean = re.sub(r'matplotlib\.use\([^)]*\)', '', code_clean)

    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.patches as patches
    from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
    import numpy as np

    plt.close('all')
    plt.rcdefaults()

    # ── Pre-built helpers — LLM can call these without defining them ──────────
    def draw_box(ax, x, y, w, h, label, sublabel=None,
                 fc='#4A90D9', ec='#2D6A9F', tc='white', fs=11):
        r = FancyBboxPatch((x, y), w, h, boxstyle='round,pad=4',
                           facecolor=fc, edgecolor=ec, linewidth=1.5, zorder=3)
        ax.add_patch(r)
        ly = y + h/2 + (0 if not sublabel else -8)
        ax.text(x+w/2, ly, label, ha='center', va='center',
                color=tc, fontsize=fs, fontweight='bold', zorder=4)
        if sublabel:
            ax.text(x+w/2, y+h/2+10, sublabel, ha='center', va='center',
                    color=tc, fontsize=fs-2, alpha=0.85, zorder=4)

    def draw_arrow(ax, x1, y1, x2, y2, label=None,
                   color='#555555', style='solid', bidi=False):
        ls = '--' if style == 'dashed' else '-'
        arr = '<->' if bidi else '->'
        ax.annotate('', xy=(x2, y2), xytext=(x1, y1),
                    arrowprops=dict(arrowstyle=arr, color=color, lw=1.8,
                                    linestyle=ls, connectionstyle='arc3,rad=0.0'),
                    zorder=2)
        if label:
            ax.text((x1+x2)/2+6, (y1+y2)/2-6, label,
                    ha='left', va='center', fontsize=9, color=color)

    def draw_group(ax, x, y, w, h, label, fc='#F0F4FA', ec='#B0C4DE'):
        r = patches.Rectangle((x, y), w, h, facecolor=fc, edgecolor=ec,
                               linewidth=1.0, linestyle='--', zorder=1)
        ax.add_patch(r)
        ax.text(x+8, y+16, label, ha='left', va='center', fontsize=9,
                color='#6B7280', fontweight='bold', zorder=2)

    def draw_cylinder(ax, cx, cy, w, h, label,
                      fc='#5BAD7A', ec='#3A8C5C', tc='white', fs=10):
        ew = w * 0.3
        body = patches.Rectangle((cx-w/2, cy), w, h,
                                   facecolor=fc, edgecolor=ec, linewidth=1.5, zorder=3)
        ax.add_patch(body)
        top = patches.Ellipse((cx, cy), w, ew,
                               facecolor=fc, edgecolor=ec, linewidth=1.5, zorder=4)
        ax.add_patch(top)
        bot = patches.Ellipse((cx, cy+h), w, ew,
                               facecolor=fc, edgecolor=ec, linewidth=1.5, zorder=3)
        ax.add_patch(bot)
        ax.text(cx, cy+h/2, label, ha='center', va='center',
                color=tc, fontsize=fs, fontweight='bold', zorder=5)

    def draw_diamond(ax, cx, cy, w, h, label, fc='#E8813A', ec='#C4622A', tc='white', fs=10):
        diamond = plt.Polygon(
            [[cx, cy], [cx+w/2, cy+h/2], [cx, cy+h], [cx-w/2, cy+h/2]],
            facecolor=fc, edgecolor=ec, linewidth=1.5, zorder=3)
        ax.add_patch(diamond)
        ax.text(cx, cy+h/2, label, ha='center', va='center',
                color=tc, fontsize=fs, fontweight='bold', zorder=4)

    exec_globals = {
        'matplotlib': matplotlib, 'plt': plt, 'patches': patches,
        'FancyBboxPatch': FancyBboxPatch, 'FancyArrowPatch': FancyArrowPatch,
        'np': np, 'io': io, 'base64': base64, 'print': print,
        '__builtins__': __builtins__,
        # Pre-built helpers
        'draw_box': draw_box, 'draw_arrow': draw_arrow,
        'draw_group': draw_group, 'draw_cylinder': draw_cylinder,
        'draw_diamond': draw_diamond,
    }

    try:
        exec(code_clean, exec_globals)
    except Exception:
        err = traceback.format_exc()
        return {"error": f"Execution error:\n{err}\nCode (500 chars):\n{code_clean[:500]}"}

    figs = plt.get_fignums()
    if not figs:
        return {"error": "No figure created. Call plt.subplots() or plt.figure()."}

    fig = plt.figure(figs[-1])
    fig.patch.set_facecolor('white')
    for ax in fig.get_axes():
        ax.set_facecolor('white')

    try:
        buf_svg = io.BytesIO()
        fig.savefig(buf_svg, format='svg', bbox_inches='tight', facecolor='white')
        svg_str = buf_svg.getvalue().decode('utf-8')
        buf_png = io.BytesIO()
        fig.savefig(buf_png, format='png', dpi=200, bbox_inches='tight', facecolor='white')
        png_b64 = base64.b64encode(buf_png.getvalue()).decode('utf-8')
        plt.close('all')
        return {"svg": svg_str, "png_b64": png_b64}
    except Exception:
        plt.close('all')
        return {"error": f"Save error:\n{traceback.format_exc()}"}


if __name__ == "__main__":
    code = sys.stdin.read()
    result = execute_diagram_code(code)
    print(json.dumps(result))
