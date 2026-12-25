"""命令行持续回归评测与多参数寻优 Pipeline (CLI Benchmark Runner)。

用法示例：
1. 将最新已核对照片批次保存为基准测试集，并自动跑 4 轮参数对比寻优：
   .\.venv\Scripts\python.exe eval_benchmark.py --init-latest --sweep

2. 后续每次修改算法/更换模型后，跑一轮持续回归检测（自动与历史最高分对比）：
   .\.venv\Scripts\python.exe eval_benchmark.py --label "测试新阈值" --burst-gap 2.0 --face-thresh 0.44

3. 评测“本地 + 第三方云端视觉大模型混合引擎”效果：
   .\.venv\Scripts\python.exe eval_benchmark.py --cloud --label "本地+云端混合评测"
"""

from __future__ import annotations

import argparse
import sys

from app.benchmark import (
    REPORTS_DIR,
    create_benchmark_from_folder,
    create_benchmark_from_session,
    export_markdown_report,
    init_benchmark_tables,
    list_benchmarks_and_runs,
    run_benchmark_round,
    run_parameter_sweep,
)
from app.database import get_conn, init_db


def main() -> None:
    parser = argparse.ArgumentParser(description="冲浪人像识别多轮持续检测与评测 Pipeline")
    parser.add_argument("--suite-id", type=int, default=0, help="指定评测基准集 ID（默认取最新基准集）")
    parser.add_argument("--import-folder", type=str, default="", help="直接从已按人物分好子文件夹的标准答案目录构建新评测基准集")
    parser.add_argument("--init-latest", action="store_true", help="若尚无基准集（或显式指定），从最新照片批次冻结生成标准答案集")
    parser.add_argument("--anchors", type=int, default=1, help="生成基准集时每位学员抽取的已知定妆锚点照张数 (默认 1)")
    parser.add_argument("--sweep", action="store_true", help="自动连跑 4 组典型参数网格对比寻优")
    parser.add_argument("--cloud", action="store_true", help="启用本地+第三方云端视觉大模型混合模式评测")
    parser.add_argument("--burst-gap", type=float, default=2.5, help="连拍间隔秒数 (默认 2.5)")
    parser.add_argument("--face-thresh", type=float, default=0.42, help="人脸高置信度阈值 (默认 0.42)")
    parser.add_argument("--no-cloth", action="store_true", help="关闭冲浪板颜色+防晒服背影推测（用于测纯人脸+连拍基线）")
    parser.add_argument("--label", type=str, default="", help="本轮实验备注名称")
    args = parser.parse_args()

    init_db()
    init_benchmark_tables()

    data = list_benchmarks_and_runs(args.suite_id or None)
    suite_id = args.suite_id or data["active_suite_id"]

    if args.import_folder:
        print(f"📂 正在从本地标准答案目录 [{args.import_folder}] 构建评测基准集...")
        created = create_benchmark_from_folder(
            folder_dir=args.import_folder,
            anchors_per_student=args.anchors,
            progress_cb=lambda cur, tot, msg: print(f"  [{cur}%] {msg}"),
        )
        suite_id = created["suite_id"]
        print(
            f"✅ 已导入创建基准集 #{suite_id}: {created['name']}（共 {created['photo_count']} 张去重照片，已标注 {created['labeled_photo_count']} 张，{created['student_count']} 位人物）\n"
        )
    elif args.init_latest or not suite_id:
        with get_conn() as conn:
            latest_sess = conn.execute("SELECT id, name, photo_count FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
        if not latest_sess:
            print("[提示] 当前数据库中还没有导入过照片批次，请先在界面导入并核对一批照片。")
            sys.exit(1)
        print(f"📦 正在从批次 [{latest_sess['name']} ({latest_sess['photo_count']}张)] 构建评测金标准基准集...")
        created = create_benchmark_from_session(
            session_id=int(latest_sess["id"]),
            anchors_per_student=args.anchors,
        )
        suite_id = created["suite_id"]
        print(f"✅ 已创建基准集 #{suite_id}: {created['name']}（共 {created['labeled_photo_count']} 张有效标准答案，{created['student_count']} 位人物）\n")

    assert suite_id is not None

    if args.sweep:
        print(f"🚀 开始对基准集 #{suite_id} 执行 4 轮多参数自动对比评测 (Parameter Sweep)...")
        sweep_res = run_parameter_sweep(
            suite_id=suite_id,
            progress_cb=lambda cur, tot, msg: print(f"  [{cur}/{tot}] {msg}"),
        )
        print("\n🏆 最优参数组合结果：")
        print(f"   胜出轮次: {sweep_res['best_round']}")
        print(f"   最高 F1 : {sweep_res['best_f1_pct']}%")
        print(f"   推荐参数: {sweep_res['best_params']}")
    else:
        mode = "hybrid_cloud" if args.cloud else "local"
        print(f"🧪 正在运行单轮沙盒评测 (基准集 #{suite_id} | 模式={mode} | 连拍={args.burst_gap}s | 阈值={args.face_thresh})...")
        res = run_benchmark_round(
            suite_id=suite_id,
            round_label=args.label,
            engine_mode=mode,
            burst_gap_sec=args.burst_gap,
            face_high_thresh=args.face_thresh,
            enable_clothing_fallback=not args.no_cloth,
        )
        m = res["metrics"]
        print(f"\n📊 【{res['round_label']}】评测成绩单：")
        print(f"   - 盲测照片数 : {m['eval_photos']} 张")
        print(f"   - 精确率(防错): {m['precision_pct']}%")
        print(f"   - 召回率(防漏): {m['recall_pct']}%")
        print(f"   - F1 综合得分 : {m['f1_pct']}%")
        print(f"   - 完全一致率  : {m['exact_match_pct']}%")
        print(f"   - 错题照片数  : {m['error_count']} 张 | 耗时: {m['duration_sec']}s")
        print("   - 分渠道准确率:")
        for ch in m["channels"].values():
            p_txt = f"{ch['precision_pct']}%" if ch["precision_pct"] is not None else "未触发"
            print(f"       * {ch['label']}: {ch['correct']}/{ch['total']} ({p_txt})")

    # 打印历轮排行榜与报告路径
    updated = list_benchmarks_and_runs(suite_id)
    print("\n" + "=" * 86)
    print(f"📈 基准集 #{suite_id} 历轮持续检测排行榜 (最近 8 轮)：")
    print("-" * 86)
    print(f"{'轮次名称':<38} | {'精确率':>7} | {'召回率':>7} | {'F1得分':>7} | {'错题':>5} | {'耗时':>6}")
    print("-" * 86)
    for r in updated["runs"][:8]:
        rm = r["metrics"]
        title = r["round_label"][:36]
        print(
            f"{title:<38} | {rm['precision_pct']:>6.1f}% | {rm['recall_pct']:>6.1f}% | {rm['f1_pct']:>6.1f}% | {rm['error_count']:>4}张 | {r['duration_sec']:>5.2f}s"
        )
    print("=" * 86)
    rep_file = export_markdown_report(suite_id)
    print(f"📝 详细 Markdown 评测报告（含错题明细）已自动输出至:\n   {rep_file}\n   (目录: {REPORTS_DIR})")


if __name__ == "__main__":
    main()
