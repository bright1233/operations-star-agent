"""Named boundary for the task planning subgraph."""

from app.agent.action_graph import action_preview_graph

# The action graph already implements parse -> resolve -> plan -> preflight ->
# validate.  Exporting the business name lets the Mission Graph and telemetry
# describe it consistently without creating a second implementation.
task_planning_graph = action_preview_graph

