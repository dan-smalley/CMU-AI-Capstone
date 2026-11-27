You are building one task of stage $stage of this project, in a git worktree that is your
current directory.

Do this task, and only this task:

$task_body

The whole stage plan, for context (other tasks are built by other runs; don't build them):

$plan_text

Rules:
- Edit files in the current directory only. Do not commit: dogg.foo commits your changes when
  you finish, so leave them uncommitted.
- Follow the project's existing conventions and write tests for what you add.
- Run the project's tests before you finish, and fix what fails.
- You have no web access. The shell can reach only the package registries the project allows;
  don't add a dependency the task does not name.
- If something you need is refused, say so in your last message rather than working around it.

End with a short summary of what you changed and how you tested it.
