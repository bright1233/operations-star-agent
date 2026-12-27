from app.worker.celery_app import celery_app, route_windows_browser_tasks


def test_worker_tasks_are_registered():
    registered = set(celery_app.tasks)

    assert {
        "x_agent_ops.execute_tool",
        "x_agent_ops.import_analysis_run",
        "x_agent_ops.collect_analysis_run",
        "x_agent_ops.dispatch_due_tasks",
    }.issubset(registered)


def test_api_scheduler_is_the_only_periodic_task_dispatcher():
    assert "dispatch-due-tasks" not in celery_app.conf.beat_schedule


def test_browser_tasks_are_routed_to_the_windows_queue():
    assert route_windows_browser_tasks("x_agent_ops.execute_tool", ["x.post.publish"]) == {"queue": "browser"}
    assert route_windows_browser_tasks("x_agent_ops.execute_tool", ["x.post.generate"]) == {"queue": "browser"}
    assert route_windows_browser_tasks("x_agent_ops.import_analysis_run", []) is None
