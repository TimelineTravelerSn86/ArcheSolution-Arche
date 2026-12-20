"""The commands of the simulated terminal, group by group, typed the way a person would."""

import pytest
from terminal_helpers import terminal

from nixstudio.closure import parse_path_info, sample_json
from nixstudio.runner import EvalMode, Execution, RunnerBusyError
from nixstudio.terminal import CommandRegistry, CommandSpec, builtin_registry

HELLO = "hello-2.12.1"


# -- the registry itself --------------------------------------------------------------------
def test_the_builtin_registry_has_thirty_six_commands_each_with_a_summary_and_usage():
    registry = builtin_registry()
    infos = registry.infos()
    assert len(registry) == len(infos) == 36
    groups = [i.group for i in infos]
    assert groups == sorted(groups, key=groups.index)  # grouped: each group is one run of commands
    assert len({i.name for i in infos}) == 36
    assert all(i.summary and i.usage and i.group for i in infos)
    assert {i.group for i in infos} == {"shell", "text", "nix", "nixos"}


def test_a_command_is_found_by_name_and_a_duplicate_is_refused():
    async def handler(ctx, args):
        raise AssertionError("not called")

    registry = CommandRegistry()
    registry.add(CommandSpec("mine", "files", "does a thing", "mine [x]", handler))
    assert registry.get("mine").summary == "does a thing" and registry.get("nope") is None
    with pytest.raises(ValueError, match="already"):
        registry.add(CommandSpec("mine", "files", "again", "mine", handler))


# -- files ----------------------------------------------------------------------------------
@terminal()
async def test_ls_lists_names_sorted_and_hides_dotfiles_unless_asked(sh):
    await sh.out("touch b a .hidden")
    assert await sh.out("ls") == "README.txt\na\nb\n"
    assert (await sh.out("ls -a")).split() == [".", "..", ".hidden", "README.txt", "a", "b"]
    assert await sh.out("ls /etc") == "nixos\n"


@terminal()
async def test_ls_long_format_shows_kind_and_name_and_an_error_names_the_path(sh):
    await sh.out("mkdir d")
    long = await sh.out("ls -l")
    assert any(line.startswith("d") and line.endswith(" d") for line in long.splitlines())
    assert "cannot access '/nope': No such file or directory" in await sh.err("ls /nope", 2)
    assert "invalid option -- 'z'" in await sh.err("ls -z", 2)


@terminal()
async def test_mkdir_touch_and_rm(sh):
    await sh.out("mkdir -p a/b/c")
    assert await sh.out("ls a/b") == "c\n"
    assert "File exists" in await sh.err("mkdir a")
    await sh.out("mkdir -p a")  # -p does not mind
    await sh.out("touch x y")
    assert await sh.out("ls") == "README.txt\na\nx\ny\n"
    await sh.out("rm x")
    assert "Is a directory" in await sh.err("rm a")
    await sh.out("rm -r a")
    assert await sh.out("ls") == "README.txt\ny\n"
    assert "No such file or directory" in await sh.err("rm nope")
    await sh.out("rm -f nope")  # -f does not mind either


@terminal()
async def test_the_store_and_the_root_cannot_be_changed(sh):
    assert "Permission denied" in await sh.err("mkdir /nix/store/x")
    assert "Permission denied" in await sh.err("touch /nix/store/x")
    assert "Permission denied" in await sh.err("rm -r /")
    await sh.out("nix build nixpkgs#hello")
    assert "Permission denied" in await sh.err("rm -r /nix/store")


@terminal()
async def test_cat_reads_files_and_standard_input_and_complains_about_the_rest(sh):
    await sh.out("echo hi > f")
    assert await sh.out("cat f") == "hi\n" and await sh.out("echo piped | cat") == "piped\n"
    assert await sh.out("cat f f") == "hi\nhi\n"
    assert "cat: /nope: No such file or directory" in await sh.err("cat /nope", 1)
    assert "Is a directory" in await sh.err("cat /etc")


@terminal()
async def test_the_readme_says_how_to_start(sh):
    assert "terminal" in (await sh.out("cat README.txt")).lower()


@terminal()
async def test_echo_joins_its_arguments_and_n_drops_the_final_newline(sh):
    assert await sh.out("echo a   b") == "a b\n" and await sh.out("echo -n hi") == "hi"
    assert await sh.out("echo") == "\n"


@terminal()
async def test_pwd_cd_and_the_prompt_follow_each_other(sh):
    assert sh.info.prompt == "[demo@nixos:~]$ "
    await sh.out("mkdir -p a/b")
    turn = await sh("cd a/b")
    assert (turn.cwd, turn.prompt) == ("/home/demo/a/b", "[demo@nixos:~/a/b]$ ")
    assert (await sh("cd /etc")).prompt == "[demo@nixos:/etc]$ "
    assert (await sh("cd")).prompt == "[demo@nixos:~]$ "
    assert "Not a directory" in await sh.err("cd /etc/nixos/configuration.nix")


@terminal()
async def test_the_environment_is_listed_set_and_removed(sh):
    assert await sh.out("printenv HOME") == "/home/demo\n"
    environment = (await sh.out("env")).splitlines()
    assert "HOME=/home/demo" in environment and "USER=demo" in environment
    await sh.out("export GREETING=hello")
    assert await sh.out("env | grep GREETING") == "GREETING=hello\n"
    await sh.out("unset GREETING")
    gone = await sh("env | grep GREETING")
    assert (gone.stdout, gone.exit_code) == ("", 1)
    assert "not a valid identifier" in await sh.err("export 1x=2")


@terminal()
async def test_who_where_and_what_the_machine_is(sh):
    assert await sh.out("whoami") == "demo\n" and await sh.out("hostname") == "nixos\n"
    assert await sh.out("uname") == "Linux\n"
    assert "Linux nixos" in await sh.out("uname -a") and "x86_64" in await sh.out("uname -a")


@terminal(hostname="lab-1")
async def test_a_host_name_given_when_opening_shows_in_the_prompt_and_in_hostname(sh):
    assert await sh.out("hostname") == "lab-1\n" and sh.info.prompt == "[demo@lab-1:~]$ "


@terminal()
async def test_which_finds_commands_and_says_where_it_looked_for_the_rest(sh):
    assert (await sh.out("which ls")).strip().endswith("/bin/ls")
    err = await sh.err("which nope", 1)
    assert "no nope in (" in err and "/run/current-system/sw/bin" in err


@terminal()
async def test_history_lists_what_was_typed_with_numbers(sh):
    await sh.lines("echo one", "echo two")
    lines = (await sh.out("history")).splitlines()
    # what was typed before this line; the line asking is recorded once it has finished
    assert [line.split(None, 1) for line in lines] == [["1", "echo one"], ["2", "echo two"]]
    assert (await sh.out("history | tail -n 1")).split(None, 1) == ["3", "history\n"]


@terminal()
async def test_help_lists_commands_and_explains_one(sh):
    listing = await sh.out("help")
    assert "ls" in listing and "nix-env" in listing and "nixos-rebuild" in listing
    one = await sh.out("help ls")
    assert "ls" in one and "[" in one  # the usage line
    assert "no help for 'nonesuch'" in await sh.err("help nonesuch")


@terminal()
async def test_sudo_makes_the_next_command_run_as_root_for_that_command_only(sh):
    assert await sh.out("sudo whoami") == "root\n" and await sh.out("whoami") == "demo\n"
    assert "usage: sudo" in await sh.err("sudo", 2)
    assert "command not found" in await sh.err("sudo nonesuch", 127)


@terminal()
async def test_true_false_and_exit_codes(sh):
    assert (await sh("true")).exit_code == 0 and (await sh("false")).exit_code == 1


# -- text filters ---------------------------------------------------------------------------
async def lines_file(sh):
    await sh.out("echo b > L.txt; echo a >> L.txt; echo c >> L.txt; echo a >> L.txt")


@terminal()
async def test_sort_orders_lines_and_can_reverse_or_drop_repeats(sh):
    await lines_file(sh)
    assert await sh.out("sort L.txt") == "a\na\nb\nc\n"
    assert await sh.out("sort -r L.txt") == "c\nb\na\na\n"
    assert await sh.out("sort -u L.txt") == "a\nb\nc\n"
    assert await sh.out("cat L.txt | sort") == "a\na\nb\nc\n"


@terminal()
async def test_head_and_tail_take_the_first_or_last_lines(sh):
    await lines_file(sh)
    assert await sh.out("head -n 2 L.txt") == "b\na\n" and await sh.out("tail -n 1 L.txt") == "a\n"
    assert await sh.out("head -n 1 L.txt") == "b\n" and "invalid number of lines" in await sh.err(
        "head -n x L.txt"
    )
    assert len((await sh.out("cat L.txt | head")).splitlines()) == 4  # the default is ten


@terminal()
async def test_wc_counts_lines_words_and_bytes(sh):
    await lines_file(sh)
    assert await sh.out("wc -l L.txt") == "4 L.txt\n"
    assert await sh.out("cat L.txt | wc -w") == "4\n"
    assert await sh.out("wc -c L.txt") == "8 L.txt\n"
    fields = (await sh.out("wc L.txt")).split()
    assert fields == ["4", "4", "8", "L.txt"]


@terminal()
async def test_grep_matches_text_not_patterns_and_says_so_with_its_exit_code(sh):
    await lines_file(sh)
    assert await sh.out("grep a L.txt") == "a\na\n"
    assert await sh.out("grep -v a L.txt") == "b\nc\n"
    assert await sh.out("grep -i A L.txt") == "a\na\n"
    assert await sh.out("grep -c a L.txt") == "2\n"
    assert await sh.out("grep -n c L.txt") == "3:c\n"
    assert (await sh("grep zzz L.txt")).exit_code == 1  # nothing found is 1, not an error
    assert await sh.out("echo 'x.y' | grep 'x.y'") == "x.y\n"
    assert (await sh("echo xzy | grep 'x.y'")).exit_code == 1  # "." is a dot, not "any character"
    assert "No such file or directory" in await sh.err("grep a nope", 2)
    assert "a pattern is required" in await sh.err("grep", 2)


# -- nix-env: the user's profile and its generations ------------------------------------------
@terminal()
async def test_a_new_profile_is_empty_and_installing_puts_programs_on_the_path(sh):
    assert await sh.out("nix-env -q") == ""
    await sh.err("hello", 127)
    turn = await sh("nix-env -iA nixos.hello")
    assert turn.exit_code == 0 and "installing 'hello-2.12.1'" in turn.stderr
    assert await sh.out("nix-env -q") == f"{HELLO}\n" and await sh.out("hello") == "Hello, world!\n"
    assert "replacing old 'hello-2.12.1'" in (await sh("nix-env -iA nixos.hello")).stderr


@terminal()
async def test_the_profile_keeps_generations_that_can_be_listed_switched_and_rolled_back(sh):
    await sh("nix-env -iA nixos.hello")  # generation 1
    await sh("nix-env -iA nixos.cowsay")  # generation 2
    listing = (await sh.out("nix-env --list-generations")).splitlines()
    assert [line.split()[0] for line in listing] == ["1", "2"] and listing[-1].endswith("(current)")
    await sh("nix-env -e hello")  # generation 3
    assert await sh.out("nix-env -q") == "cowsay-3.7.0\n"
    await sh.err("hello", 127)
    await sh.out("nix-env --rollback")  # back to generation 2
    assert sorted((await sh.out("nix-env -q")).split()) == ["cowsay-3.7.0", HELLO]
    await sh.out("nix-env -G 1")  # the very first one: only hello
    assert await sh.out("nix-env -q") == f"{HELLO}\n"
    await sh.err("cowsay hi", 127)


@terminal()
async def test_searching_the_available_packages_matches_whole_names(sh):
    assert HELLO in await sh.out("nix-env -qa hello")
    assert "cowsay" in await sh.out("nix-env -qa cowsay")
    assert await sh.out("nix-env -qa nonesuch") == ""
    assert "nixos.hello" in await sh.out("nix-env -qaP hello")


@terminal()
async def test_nix_env_refuses_what_it_cannot_do_with_a_reason(sh):
    assert "attribute 'nonesuch' in selection path 'nixos.nonesuch' not found" in await sh.err(
        "nix-env -iA nixos.nonesuch", 1
    )
    assert "unrecognised flag '-x'" in await sh.err("nix-env -x", 2)
    assert "no operation specified" in await sh.err("nix-env", 1)


# -- nix-shell, nix shell, nix run ------------------------------------------------------------
@terminal()
async def test_a_command_can_be_run_in_a_shell_that_has_a_package(sh):
    turn = await sh("nix-shell -p cowsay --run 'cowsay moo'")
    assert turn.exit_code == 0 and "< moo >" in turn.stdout and "^__^" in turn.stdout
    await sh.err("cowsay moo", 127)  # outside, it is still not there
    assert "< hey >" in await sh.out("nix shell nixpkgs#cowsay -c cowsay hey")


@terminal()
async def test_an_interactive_nix_shell_nests_and_exit_leaves_one_level(sh):
    assert sh.info.shell_depth == 0
    turn = await sh("nix-shell -p cowsay")
    assert turn.prompt.startswith("[nix-shell:") and sh.info.shell_depth == 1
    assert await sh.out("echo $IN_NIX_SHELL") == "impure\n"
    assert "< in >" in await sh.out("cowsay in")
    await sh("nix-shell -p hello")
    assert sh.info.shell_depth == 2 and await sh.out("hello") == "Hello, world!\n"
    assert (await sh("exit")).ended is False and sh.info.shell_depth == 1
    await sh.out("cowsay still")  # the outer shell kept its package
    await sh("exit")
    assert sh.info.shell_depth == 0 and sh.info.prompt == "[demo@nixos:~]$ "
    await sh.err("cowsay outside", 127)


@terminal()
async def test_nix_shell_cannot_nest_forever_or_start_from_nothing(sh):
    for _ in range(8):
        await sh.out("nix-shell -p hello")
    assert sh.info.shell_depth == 8
    assert "nested too deeply (at most 8 levels)" in await sh.err("nix-shell -p hello", 1)
    assert sh.info.shell_depth == 8  # the refused one entered nothing
    await sh.out("exit")
    await sh.out("nix-shell -p hello")  # and there is room again after leaving one
    assert "undefined variable 'nonesuch'" in await sh.err("nix-shell -p nonesuch", 1)


@terminal()
async def test_nix_run_runs_a_program_and_passes_its_arguments(sh):
    turn = await sh("nix run nixpkgs#hello")
    assert turn.stdout == "Hello, world!\n" and "will be fetched" in turn.stderr
    assert await sh.out("nix run nixpkgs#hello -- --version") == "hello (GNU Hello) 2.12.1\n"
    assert "does not provide attribute" in await sh.err("nix run nixpkgs#nonesuch")


@terminal()
async def test_a_package_is_only_fetched_the_first_time_it_is_needed(sh):
    first = await sh("nix run nixpkgs#hello")
    second = await sh("nix run nixpkgs#hello")
    assert "copying path" in first.stderr and second.stderr == ""


# -- the store: path-info, why-depends, builds ---------------------------------------------------
@terminal()
async def test_path_info_lists_the_store_path_its_closure_and_sizes(sh):
    single = await sh.out("nix path-info nixpkgs#hello")
    assert single.startswith("/nix/store/") and single.strip().endswith(f"-{HELLO}")
    closure = (await sh.out("nix path-info -r nixpkgs#hello")).splitlines()
    assert len(closure) == 5 and closure[0] == single.strip()
    human = await sh.out("nix path-info -rsh nixpkgs#hello")
    assert "29.6 MiB" in human and "221.2 KiB" in human


@terminal()
async def test_the_closure_the_terminal_reports_is_the_one_the_closure_view_analyses(sh):
    sample = parse_path_info(sample_json("hello"))
    mine = {
        line.split("\t")[0]: int(line.split("\t")[1])
        for line in (await sh.out("nix path-info -rs nixpkgs#hello")).splitlines()
    }
    assert mine == {p.path: p.size for p in sample.packages.values()}  # same paths, same sizes
    total = await sh.out("nix path-info -S nixpkgs#hello")
    assert int(total.split("\t")[1]) == sum(p.size for p in sample.packages.values())


@terminal()
async def test_why_depends_shows_a_chain_or_says_there_is_none(sh):
    chain = await sh.out("nix why-depends nixpkgs#hello nixpkgs#glibc")
    assert chain.splitlines()[0].endswith(HELLO) and "glibc-2.38-27" in chain
    assert "does not depend on" in await sh.err("nix why-depends nixpkgs#hello nixpkgs#cowsay")
    assert "expected two installables" in await sh.err("nix why-depends nixpkgs#hello", 2)


@terminal()
async def test_building_links_the_result_into_the_working_directory(sh):
    assert await sh.out("nix build nixpkgs#hello") == ""
    assert (await sh.out("readlink result")).strip().endswith(f"-{HELLO}")
    assert (
        await sh.out("ls result/bin") == "hello\n"
        and await sh.out("./result/bin/hello") == "Hello, world!\n"
    )
    assert (await sh.out("nix path-info ./result")).strip().endswith(f"-{HELLO}")
    await sh.out("nix-build '<nixpkgs>' -A hello")  # the old command gives the same path
    assert (await sh.out("nix-build '<nixpkgs>' -A hello")).strip().endswith(f"-{HELLO}")
    assert "attribute 'nonesuch'" in await sh.err("nix-build '<nixpkgs>' -A nonesuch")


@terminal()
async def test_search_prints_matching_packages_with_their_descriptions(sh):
    found = await sh.out("nix search nixpkgs cow")
    assert found.startswith("* legacyPackages.x86_64-linux.cowsay (3.7.0)\n  ")
    assert "no results" in await sh.err("nix search nixpkgs zzzz")
    assert "expected a package set" in await sh.err("nix search", 2)
    assert "not available in this simulation" in await sh.err("nix search nixos hello")


@terminal()
async def test_the_nix_command_lists_its_subcommands_and_refuses_unknown_ones(sh):
    listing = await sh.out("nix")
    for name in ("search", "shell", "run", "path-info", "why-depends", "build", "eval", "repl"):
        assert name in listing
    assert await sh.out("nix --version") == "nix (Nix) 2.18.1\n"
    assert "'frob' is not a recognised command" in await sh.err("nix frob")


# -- evaluating: the only commands that reach the runner ------------------------------------------
class RecordingRunner:
    """A runner that records what it was asked and answers as told."""

    def __init__(self, stdout="ok\n", stderr="", exit_code=0, timed_out=False, error=None):
        self.answer = (stdout, stderr, exit_code, timed_out)
        self.error, self.requests = error, []

    async def run(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        out, err, code, timed_out = self.answer
        return Execution(
            "fake", "cmd", out, err, None if timed_out else code, 1.0, timed_out=timed_out
        )


@terminal()
async def test_nix_eval_prints_the_value_the_runner_answers(sh):
    assert await sh.out("nix eval --expr '1 + 1'") == "2\n"
    assert await sh.out("nix-instantiate --eval -E 'let x = 2; in x * 21'") == "42\n"
    assert await sh.out("nix eval --impure --expr '1 + 1'") == "2\n"  # harmless flags are accepted


@terminal()
async def test_an_expression_can_come_from_a_file_of_the_machine(sh):
    await sh.out("echo '1 + 1' > e.nix")
    assert await sh.out("nix-instantiate --eval e.nix") == "2\n"
    assert await sh.out("nix eval --file e.nix") == "2\n"
    assert "nope.nix: No such file or directory" in await sh.err("nix-instantiate --eval nope.nix")


@terminal()
async def test_instantiate_without_eval_gives_a_derivation_path(sh):
    out = await sh.out("nix-instantiate -E 'derivation {}'")
    assert out.startswith("/nix/store/") and out.endswith(".drv\n")


@terminal(runner=RecordingRunner())
async def test_the_request_to_the_runner_carries_the_mode_and_the_json_flag(sh):
    runner = sh.service._services.runner
    await sh.out("nix eval --json --expr '{ a = 1; }'")
    await sh.out("nix-instantiate -E 'derivation {}'")
    await sh.out("nix-instantiate --eval -E '1'")
    plain, drv, ev = runner.requests
    assert (plain.code, plain.mode, plain.json_output) == ("{ a = 1; }", EvalMode.EVAL, True)
    assert (drv.mode, drv.json_output) == (EvalMode.INSTANTIATE, False)
    assert (ev.code, ev.mode) == ("1", EvalMode.EVAL)


@terminal(runner=RecordingRunner(stdout="", stderr="error: undefined variable 'x'\n", exit_code=1))
async def test_an_evaluation_error_is_the_commands_error_with_the_runners_status(sh):
    turn = await sh("nix eval --expr x")
    assert turn.exit_code == 1 and "undefined variable 'x'" in turn.stderr and turn.stdout == ""


@terminal(runner=RecordingRunner(timed_out=True))
async def test_an_evaluation_that_runs_too_long_says_so_with_status_124(sh):
    turn = await sh("nix eval --expr loop")
    assert turn.exit_code == 124 and "timed out" in turn.stderr


@terminal(runner=RecordingRunner(error=RunnerBusyError("too many cells are running")))
async def test_a_runner_that_refuses_is_reported_as_an_error_not_a_crash(sh):
    turn = await sh("nix eval --expr 1")
    assert turn.exit_code == 1 and "too many cells are running" in turn.stderr
    assert (await sh("echo still works")).stdout == "still works\n"


@terminal(runner=None)
async def test_without_a_runner_evaluation_says_it_is_not_available(sh):
    for line in ("nix eval --expr 1", "nix-instantiate --eval -E 1", "nix repl"):
        assert "not available in this terminal" in await sh.err(line)


@terminal(eval_enabled=False)
async def test_evaluation_can_be_switched_off_by_a_setting(sh):
    assert "not available in this terminal" in await sh.err("nix eval --expr 1")


@terminal()
async def test_what_cannot_be_evaluated_is_refused_with_a_reason(sh):
    assert "installables" in await sh.err("nix eval nixpkgs#hello")
    assert "unsupported option" in await sh.err("nix eval --extra-thing", 2)
    assert "give one expression" in await sh.err("nix-instantiate --eval")


# -- nix repl ---------------------------------------------------------------------------------
@terminal()
async def test_the_repl_evaluates_lines_keeps_bindings_and_leaves_with_q(sh):
    welcome = await sh.out("nix repl")
    assert welcome.startswith("Welcome to Nix 2.18.1")
    assert (await sh("1 + 1")).prompt == "nix-repl> " and sh.info.mode == "repl"
    assert await sh.out("1 + 1") == "2\n"
    assert await sh.out("x = 2") == "" and await sh.out("y = 3") == ""
    assert await sh.out("") == ""  # a blank line does nothing
    assert "The following commands are available" in await sh.out(":?")
    assert "unknown command ':zzz'" in await sh.err(":zzz")
    assert (await sh(":q")).prompt == "[demo@nixos:~]$ " and sh.info.mode == "shell"
    assert await sh.out("echo back") == "back\n"


@terminal(runner=RecordingRunner())
async def test_a_repl_line_is_evaluated_with_the_bindings_wrapped_around_it(sh):
    runner = sh.service._services.runner
    await sh.out("nix repl")
    await sh.out("x = 2")
    await sh.out("x * 21")
    assert runner.requests[-1].code == "let x = (2); in (x * 21)"
    await sh.out("x = 5")  # rebinding replaces
    await sh.out("x")
    assert runner.requests[-1].code == "let x = (5); in (x)"


@terminal(runner=RecordingRunner())
async def test_a_line_with_no_bindings_is_sent_as_it_was_typed(sh):
    runner = sh.service._services.runner
    await sh.out("nix repl")
    await sh.out("builtins.length [ 1 2 3 ]")
    assert runner.requests[-1].code == "builtins.length [ 1 2 3 ]"


@terminal()
async def test_the_repl_limits_how_many_variables_it_keeps(sh):
    await sh.out("nix repl")
    for number in range(20):
        await sh.out(f"v{number} = {number}")
    assert "at most 20 variables" in await sh.err("extra = 1")
    await sh.out("v0 = 99")  # rebinding one that exists is fine


# -- NixOS itself ---------------------------------------------------------------------------------
@terminal()
async def test_nixos_version_and_the_unprivileged_rebuild(sh):
    assert await sh.out("nixos-version") == "24.05.20240630.c7def04 (Uakari)\n"
    assert "you must run this as root (try: sudo nixos-rebuild switch)" in await sh.err(
        "nixos-rebuild switch"
    )
    assert "expected an action" in await sh.err("sudo nixos-rebuild", 2)
    assert "unsupported option '--bogus'" in await sh.err("sudo nixos-rebuild switch --bogus", 2)


async def enable(sh, line="services.openssh.enable = true;"):
    await sh.out(f"echo '{line}' >> /etc/nixos/configuration.nix")


@terminal()
async def test_rebuilding_with_a_changed_configuration_makes_a_generation_and_starts_services(sh):
    await enable(sh)
    inactive = await sh("systemctl is-active sshd")
    assert (inactive.stdout, inactive.exit_code) == (
        "inactive\n",
        3,
    )  # as systemd: 3 is "not active"
    turn = await sh("sudo nixos-rebuild switch")
    assert turn.exit_code == 0 and "building the system configuration" in turn.stderr
    assert "sshd.service" in turn.stderr and "started" in turn.stderr
    assert await sh.out("systemctl is-active sshd") == "active\n"
    assert "Active: active (running)" in await sh.out("systemctl status sshd")
    listing = (await sh.out("nixos-rebuild list-generations")).splitlines()
    assert [row.split()[0] for row in listing[1:]] == ["1", "2"] and listing[-1].endswith("current")


@terminal()
async def test_rebuilding_an_unchanged_configuration_makes_no_new_generation(sh):
    await sh("sudo nixos-rebuild switch")
    rows = (await sh.out("nixos-rebuild list-generations")).splitlines()
    assert len(rows) == 2  # the header and the one generation there already was


@terminal()
async def test_test_and_boot_and_dry_build_do_less_than_switch(sh):
    await enable(sh)
    await sh("sudo nixos-rebuild dry-build")
    assert len((await sh.out("nixos-rebuild list-generations")).splitlines()) == 2
    await sh("sudo nixos-rebuild test")
    assert await sh.out("systemctl is-active sshd") == "active\n"  # running now...
    assert len((await sh.out("nixos-rebuild list-generations")).splitlines()) == 2  # ...not kept
    boot = await sh("sudo nixos-rebuild boot")
    assert "used from the next boot" in boot.stderr
    assert len((await sh.out("nixos-rebuild list-generations")).splitlines()) == 3


@terminal()
async def test_a_system_build_links_result_to_the_new_system(sh):
    await sh("sudo nixos-rebuild build")
    assert "nixos-system-nixos-" in (await sh.out("readlink result"))


@terminal()
async def test_rolling_back_returns_to_the_previous_generation_and_stops_its_extra_services(sh):
    await enable(sh)
    await sh("sudo nixos-rebuild switch")
    turn = await sh("sudo nixos-rebuild switch --rollback")
    assert turn.exit_code == 0 and "switching profile from version 2 to version 1" in turn.stderr
    assert "stopping the following units: sshd.service" in turn.stderr
    assert (await sh("systemctl is-active sshd")).stdout == "inactive\n"
    assert "no generation older than the current (1)" in await sh.err(
        "sudo nixos-rebuild switch --rollback"
    )


@terminal()
async def test_the_host_name_in_the_configuration_applies_on_switch(sh):
    await sh.out("echo 'networking.hostName = \"studio\";' >> /etc/nixos/configuration.nix")
    await sh("sudo nixos-rebuild switch")
    assert await sh.out("hostname") == "studio\n" and sh.info.prompt == "[demo@studio:~]$ "


@terminal()
async def test_a_configuration_with_a_mistake_is_refused_the_way_nix_would(sh):
    await enable(sh, "environment.systemPackages = with pkgs; [ nonesuch ];")
    assert "undefined variable 'nonesuch'" in await sh.err("sudo nixos-rebuild switch")


@terminal()
async def test_enabling_a_service_that_does_not_exist_is_refused(sh):
    await enable(sh, "services.nonesuch.enable = true;")
    assert "option `services.nonesuch.enable' does not exist" in await sh.err(
        "sudo nixos-rebuild switch"
    )


@terminal()
async def test_a_package_in_the_configuration_is_fetched_and_available_after_a_switch(sh):
    await sh.err("cowsay hi", 127)
    await enable(sh, "environment.systemPackages = with pkgs; [ cowsay ];")
    turn = await sh("sudo nixos-rebuild switch")
    assert turn.exit_code == 0 and "cowsay" in turn.stderr
    assert "< hi >" in await sh.out("cowsay hi")


@terminal()
async def test_systemctl_reports_units_and_their_exit_codes(sh):
    assert "journald" in await sh.out("systemctl status systemd-journald")
    assert (await sh("systemctl is-active nonesuch")).exit_code == 3
    assert "Unit nonesuch.service could not be found" in await sh.err(
        "systemctl status nonesuch", 4
    )
    assert "usage: systemctl" in await sh.err("systemctl", 2)
