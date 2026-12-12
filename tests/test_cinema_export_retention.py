"""The bounded export history retains the last successful export."""

import cf_cinema as cinema


def test_last_good_survives_failed_attempts_and_is_replaced(tmp_path):
    project = cinema.create_project(tmp_path, "Retention")
    pid = project["id"]
    cinema.begin_export(tmp_path, project, "good", ["principal"])
    cinema.finish_export(tmp_path, pid, "good", "concluído", summary={"principal": {"film": "original"}})
    for number in range(25):
        job = f"failed_{number}"
        cinema.begin_export(tmp_path, project, job, ["principal"])
        cinema.finish_export(tmp_path, pid, job, "falhou")

    saved = cinema.load_project(tmp_path, pid)
    assert len(saved["exports"]) == 20
    assert saved["last_good"] == "good"
    good = next(entry for entry in saved["exports"] if entry["job_id"] == saved["last_good"])
    assert good["summary"] == {"principal": {"film": "original"}}
    assert saved["exports"][-1]["job_id"] == "failed_24"

    cinema.begin_export(tmp_path, project, "new_good", ["principal"])
    cinema.finish_export(tmp_path, pid, "new_good", "concluído", finished=9999999999)
    cinema.begin_export(tmp_path, project, "next", ["principal"])
    saved = cinema.load_project(tmp_path, pid)
    assert len(saved["exports"]) == 20
    assert saved["last_good"] == "new_good"
    assert any(entry["job_id"] == "new_good" for entry in saved["exports"])
    assert all(entry["job_id"] != "good" for entry in saved["exports"])
