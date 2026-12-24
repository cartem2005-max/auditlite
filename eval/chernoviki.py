"""Насколько верно ИИ узнаёт особенности пекарни. Запуск: python -m eval.chernoviki tune|control [повторов]. Нужен ключ, стоит меньше цента за рассказ."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from app import drafter
from eval.opisaniya import CONTROL, TUNE


def right(yes: str, no: str) -> dict[str, bool]:
    return {k: True for k in yes.split()} | {k: False for k in no.split()}


def main(which: str = "tune", times: int = 1) -> None:
    texts = {"tune": TUNE, "control": CONTROL}[which]
    jobs = [(n, about, right(yes, no), maybe.split()) for n, (about, yes, no, maybe) in enumerate(texts) for _ in range(times)]
    with ThreadPoolExecutor(6) as pool:
        drafts = list(pool.map(lambda job: drafter.ask(job[1]), jobs))
    hit = lost = extra = wrong = failed = 0
    answers: dict[int, set] = {}
    for (n, about, truth, maybe), draft in zip(jobs, drafts):
        answers.setdefault(n, set()).add(json.dumps({k: v["has"] for k, v in draft.features.items()}, sort_keys=True))
        got = {k: v["has"] for k, v in draft.features.items() if k not in maybe}
        failed += draft.status != "ok"
        hit += sum(got.get(k) == v for k, v in truth.items())
        wrong += sum(k in got and got[k] != v for k, v in truth.items())
        lost += sum(k not in got for k in truth)
        extra += sum(k not in truth for k in got)
        if got != truth or draft.missing or draft.dropped:
            print(f"{n}. {about}\n   лишнее: { {k: draft.features[k] for k in got if k not in truth} } пропущено: {[k for k in truth if k not in got]}"
                  f" наоборот: {[k for k in truth if k in got and got[k] != truth[k]]} не из базы: {draft.missing} отброшено кодом: {draft.dropped}")
    money = sum(d.tokens_in * 2 + d.tokens_out * 10 for d in drafts) / 1e6
    ms = sorted(d.ms for d in drafts)
    print(f"\n{which}: рассказов {len(texts)}, прогонов {len(jobs)}, сбоев {failed}")
    print(f"узнано верно {hit} из {hit + lost + wrong}, пропущено {lost}, наоборот {wrong}, лишнего {extra}")
    print(f"одинаковый ответ при повторах: {sum(len(a) == 1 for a in answers.values())} из {len(texts)}")
    print(f"цена ${money:.3f}, на рассказ {money / len(jobs) * 100:.2f} цента, время {ms[len(ms) // 2]} мс, самое долгое {ms[-1]} мс")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tune", int(sys.argv[2]) if len(sys.argv) > 2 else 1)
