"""The shell language and the file system under it: how a typed line is read, expanded, run."""

import asyncio

import pytest
from terminal_helpers import terminal

from nixstudio.terminal.shell import (
    Op,
    ShellSyntaxError,
    Word,
    expand_word,
    expand_words,
    is_assignment,
    parse,
    tokenize,
)
from nixstudio.terminal.vfs import FsError, Node, VirtualFS, join


def words(line):
    """The words of a line as plain text (quotes already resolved)."""
    return [t.literal for t in tokenize(line) if isinstance(t, Word)]


def structure(line):
    """A parsed line as ``[(operator, [[words of each stage]], [redirect of each stage])]``."""
    return [
        (
            segment.operator,
            [[w.literal for w in stage.words] for stage in segment.stages],
            [
                stage.redirect and (stage.redirect[0].literal, stage.redirect[1])
                for stage in segment.stages
            ],
        )
        for segment in parse(tokenize(line))
    ]


# -- reading a line: words and quotes -------------------------------------------------------
def test_words_are_separated_by_whitespace():
    assert words("  echo   a\tb \n c ") == ["echo", "a", "b", "c"]
    assert tokenize("") == [] and tokenize("   ") == []


def test_quotes_keep_spaces_and_are_removed():
    assert words("echo 'a  b' \"c  d\" e") == ["echo", "a  b", "c  d", "e"]
    assert words("echo pre'fix'\"es\"") == ["echo", "prefixes"]  # one word from three pieces


def test_a_backslash_makes_the_next_character_literal():
    assert words(r"echo a\ b \$x \*") == ["echo", "a b", "$x", "*"]


def test_a_comment_runs_to_the_end_of_the_line_but_only_at_the_start_of_a_word():
    assert words("echo hi # not shown") == ["echo", "hi"]
    assert words("echo a#b") == ["echo", "a#b"]
    assert words("# nothing at all") == []


def test_operators_are_their_own_tokens_even_without_spaces():
    kinds = [(type(t).__name__, getattr(t, "text", None)) for t in tokenize("a|b&&c||d;e>f>>g")]
    assert [text for kind, text in kinds if kind == "Op"] == ["|", "&&", "||", ";", ">", ">>"]
    assert [t.text for t in tokenize("a>>b") if isinstance(t, Op)] == [">>"]  # not two ">"


def test_a_command_substitution_stays_in_one_word_even_with_spaces_and_operators():
    assert words("echo $(echo a | tr b) x") == ["echo", "$(echo a | tr b)", "x"]
    assert words('echo "$(echo "x y")"') == ["echo", '$(echo "x y")']


@pytest.mark.parametrize(
    "line,message",
    [
        ("echo a & echo b", "background jobs"),
        ("cat < file", "input redirection"),
        ("cat <<EOF", "input redirection"),
        ("echo `date`", "backticks are not supported"),
        ("echo 'open", "unterminated single quote"),
        ('echo "open', "unterminated double quote"),
        ("echo $(open", "unterminated"),
        ("echo trailing\\", "backslash at the end"),
    ],
)
def test_constructs_that_are_not_supported_are_refused_with_a_reason(line, message):
    with pytest.raises(ShellSyntaxError, match=message):
        tokenize(line)


@pytest.mark.parametrize("line", ["echo *", "ls *.nix", "echo a?b", "echo [ab]", "A=*", "echo x*"])
def test_globs_are_refused_instead_of_being_silently_misread(line):
    with pytest.raises(ShellSyntaxError, match="globs .* are not supported"):
        tokenize(line)


@pytest.mark.parametrize(
    "line", ["echo '*'", 'echo "a?b"', r"echo \*", "echo $?", "echo $(echo '*')"]
)
def test_quoted_or_escaped_glob_characters_and_the_status_variable_are_fine(line):
    tokenize(line)


def test_the_error_inside_a_substitution_is_found_when_that_inner_line_is_read():
    # the outer line reads $(...) as one word; its body is read (and refused) when it runs
    assert tokenize("echo $(echo hi*)")


# -- is this word an assignment? ------------------------------------------------------------
@pytest.mark.parametrize(
    "text,expected",
    [
        ("A=1", True),
        ("_a1=x", True),
        ("A=", True),
        ("1A=x", False),
        ("=x", False),
        ("a-b=1", False),
        ("plain", False),
    ],
)
def test_only_a_plain_name_before_the_equals_sign_makes_an_assignment(text, expected):
    assert is_assignment(tokenize(text)[0]) is expected


def test_a_quoted_equals_sign_is_not_an_assignment():
    assert is_assignment(tokenize("'A=1'")[0]) is False


# -- expanding words -------------------------------------------------------------------------
def expand(text, env=None, status=0, substitute=None):
    async def never(command):
        raise AssertionError(f"unexpected substitution of {command!r}")

    word = next(t for t in tokenize(text) if isinstance(t, Word))
    return asyncio.run(expand_word(word, env or {}, status, substitute or never))


def test_variables_are_replaced_and_unset_ones_are_empty():
    env = {"A": "1", "HOME": "/home/demo"}
    assert expand("$A", env) == ["1"]
    assert expand("${A}x", env) == ["1x"]
    assert expand("$A$A", env) == ["11"]
    assert expand('"v=$A"', env) == ["v=1"]
    assert expand("$MISSING", env) == []  # unquoted and empty: no argument at all
    assert expand('"$MISSING"', env) == [""]  # quoted and empty: one empty argument


def test_an_unquoted_value_with_spaces_splits_into_several_arguments_but_a_quoted_one_does_not():
    env = {"LIST": "a  b   c"}
    assert expand("$LIST", env) == ["a", "b", "c"]
    assert expand('"$LIST"', env) == ["a  b   c"]
    assert expand("'$LIST'", env) == ["$LIST"]  # single quotes expand nothing


def test_the_status_of_the_last_command_is_a_variable():
    assert expand("$?", status=3) == ["3"] and expand('"code $?"', status=0) == ["code 0"]


def test_a_home_shortcut_expands_only_at_the_start_of_an_unquoted_word():
    env = {"HOME": "/home/demo"}
    assert expand("~", env) == ["/home/demo"] and expand("~/x", env) == ["/home/demo/x"]
    assert expand("'~'", env) == ["~"] and expand("a~", env) == ["a~"]


def test_a_dollar_that_does_not_start_a_name_stays_as_it_is():
    for text in ("a$", "$", "$1x", "$-"):
        assert expand(text) == [text]


def test_an_escaped_dollar_inside_double_quotes_is_literal():
    assert expand('"cost \\$5 and $A"', {"A": "x"}) == ["cost $5 and x"]


def test_a_command_substitution_is_run_and_its_output_used():
    asked = []

    async def substitute(command):
        asked.append(command)
        return "one two"

    assert expand("$(echo x)", substitute=substitute) == ["one", "two"]  # split, like a variable
    assert expand('"$(echo x)"', substitute=substitute) == ["one two"]
    assert expand("pre$(echo x)", substitute=substitute) == ["preone", "two"]
    assert asked == ["echo x"] * 3


def test_several_words_are_expanded_in_order():
    async def never(command):
        raise AssertionError(command)

    env = {"A": "1 2"}
    result = asyncio.run(expand_words(tokenize("echo $A '$A' x"), env, 0, never))
    assert result == ["echo", "1", "2", "$A", "x"]


# -- parsing: segments, pipelines, redirection ------------------------------------------------
def test_a_line_is_segments_joined_by_operators():
    assert structure("a; b && c || d") == [
        (None, [["a"]], [None]),
        (";", [["b"]], [None]),
        ("&&", [["c"]], [None]),
        ("||", [["d"]], [None]),
    ]


def test_a_pipeline_is_stages_joined_by_pipes_inside_one_segment():
    assert structure("a x | b | c y z") == [
        (None, [["a", "x"], ["b"], ["c", "y", "z"]], [None] * 3)
    ]


def test_a_redirection_belongs_to_its_stage_and_says_whether_it_appends():
    assert structure("echo hi > out.txt") == [(None, [["echo", "hi"]], [("out.txt", False)])]
    assert structure("echo hi >> out.txt") == [(None, [["echo", "hi"]], [("out.txt", True)])]
    assert structure("a | b > f")[0][2] == [None, ("f", False)]
    assert structure("> f echo hi") == [(None, [["echo", "hi"]], [("f", False)])]  # before or after


@pytest.mark.parametrize(
    "line,message",
    [
        ("echo a ; ; echo b", "unexpected ';'"),
        ("; echo", "unexpected ';'"),
        ("&& echo", "unexpected '&&'"),
        ("| echo a", "unexpected '|'"),
        ("echo a |", "a pipe has nothing after it"),
        ("echo a &&", "nothing follows '&&'"),
        ("echo a || ", "nothing follows '||'"),
        ("echo a >", "expected a file name after the redirection"),
        ("echo a > f > g", "only one output redirection"),
        ("echo > > f", "only one output redirection"),
        ("> f", "a redirection needs a command"),
    ],
)
def test_a_badly_formed_line_is_refused_with_what_is_wrong(line, message):
    with pytest.raises(ShellSyntaxError, match=message):
        parse(tokenize(line))


def test_an_empty_line_or_only_a_trailing_semicolon_parses_to_nothing_or_one_segment():
    assert parse(tokenize("")) == [] and len(parse(tokenize("echo a;"))) == 1


# -- running a line --------------------------------------------------------------------------
@terminal()
async def test_the_status_of_a_line_is_the_status_of_its_last_command(sh):
    assert (await sh("true")).exit_code == 0 and (await sh("false")).exit_code == 1
    assert (await sh("false; true")).exit_code == 0 and (await sh("true; false")).exit_code == 1
    assert (await sh("nonexistent-command")).exit_code == 127
    assert await sh.out("false; echo $?") == "1\n"


@terminal()
async def test_and_or_run_the_right_hand_side_only_when_the_status_says_so(sh):
    assert await sh.out("true && echo yes || echo no") == "yes\n"
    assert await sh.out("false && echo yes || echo no") == "no\n"
    assert await sh.out("false || echo recovered") == "recovered\n"
    assert await sh.out("true || echo skipped") == ""
    assert await sh.out("false && echo a && echo b; echo c") == "c\n"


@terminal()
async def test_a_pipeline_feeds_each_commands_output_to_the_next_and_keeps_the_last_status(sh):
    assert await sh.out("echo hello world | grep world") == "hello world\n"
    assert await sh.out("echo b; echo a") == "b\na\n"
    no_match = await sh("echo hello | grep zzz")
    assert (no_match.stdout, no_match.exit_code) == ("", 1)
    assert await sh.out("false | echo still-runs") == "still-runs\n"  # only the last status counts


@terminal()
async def test_variables_are_set_for_one_command_or_for_the_shell(sh):
    assert await sh.out("FOO=bar env | grep FOO") == "FOO=bar\n"
    assert (await sh("printenv FOO")).exit_code == 1  # the one-command value did not stay
    await sh.out("FOO=kept")  # alone on a line: it stays in this shell
    assert await sh.out("echo $FOO") == "kept\n"
    assert await sh.out("FOO=once echo $FOO") == "kept\n"  # the line's own $FOO is read first
    assert await sh.out("echo $FOO") == "kept\n"


@terminal()
async def test_export_and_unset_change_what_programs_see(sh):
    await sh.out("export A=1")
    assert await sh.out("printenv A") == "1\n"
    await sh.out("unset A")
    assert (await sh("printenv A")).exit_code == 1


@terminal()
async def test_quotes_and_expansion_work_together_on_a_real_line(sh):
    assert (
        await sh.out("echo 'a  b' \"c $HOME\" \\$x ~ ~/y")
        == "a  b c /home/demo $x /home/demo /home/demo/y\n"
    )
    assert await sh.out("X='1  2'; echo $X; echo \"$X\"") == "1 2\n1  2\n"


@terminal()
async def test_a_command_substitution_runs_a_command_and_uses_its_output(sh):
    assert await sh.out("echo $(whoami)") == "demo\n"
    assert await sh.out("echo $(echo $(echo deep))") == "deep\n"
    assert await sh.out('echo "[$(echo a   b)]"') == "[a b]\n"  # echo itself joins its arguments
    assert await sh.out("X=$(hostname); echo $X") == "nixos\n"


@terminal()
async def test_substitutions_nest_to_three_levels_and_then_report_it_like_a_failing_inner_command(
    sh,
):
    assert await sh.out("echo $(echo $(echo $(echo ok)))") == "ok\n"
    turn = await sh("echo $(echo $(echo $(echo $(echo deep))))")
    assert "nested too deeply" in turn.stderr
    assert turn.stdout == "\n" and turn.exit_code == 0  # as bash: echo ran, with an empty argument


@terminal()
async def test_redirection_writes_and_appends_files_of_the_simulated_machine(sh):
    await sh.out("echo one > f.txt")
    await sh.out("echo two >> f.txt")
    assert await sh.out("cat f.txt") == "one\ntwo\n"
    await sh.out("echo fresh > f.txt")  # > starts over
    assert await sh.out("cat f.txt") == "fresh\n"
    assert await sh.out("echo shown > f.txt") == ""  # nothing reaches the screen


@terminal()
async def test_redirecting_to_dev_null_throws_the_output_away_and_creates_no_file(sh):
    assert await sh.out("echo noise > /dev/null") == ""
    assert await sh.out("echo more >> /dev/null") == ""
    assert not sh.machine.fs.exists("/dev/null") and not sh.machine.fs.exists("/dev")


@terminal()
async def test_a_redirection_that_cannot_be_written_says_why_and_fails(sh):
    err = await sh.err("echo x > /nope/f.txt", 1)
    assert "bash: /nope/f.txt: No such file or directory" in err
    assert "Permission denied" in await sh.err("echo x > /nix/store/new")
    assert "ambiguous redirect" in await sh.err("echo x > $UNSET_NAME")


@terminal()
async def test_stderr_is_not_redirected_so_an_error_still_reaches_the_screen(sh):
    turn = await sh("cat /missing > out.txt")
    assert "No such file" in turn.stderr and turn.exit_code == 1
    assert await sh.out("cat out.txt") == ""


@terminal()
async def test_a_syntax_error_is_output_with_status_two_and_changes_nothing(sh):
    turn = await sh("echo a & echo b")
    assert (turn.stdout, turn.exit_code) == ("", 2) and "syntax error" in turn.stderr
    assert "background jobs" in turn.stderr
    assert await sh.out("echo $?") == "2\n"  # and later lines can see the status


@terminal()
async def test_an_unknown_command_is_127_in_the_wording_of_a_real_shell(sh):
    assert await sh.err("frobnicate --now", 127) == "bash: frobnicate: command not found\n"


@terminal()
async def test_a_program_can_be_run_by_its_path_from_the_profile_or_a_build_result(sh):
    await sh.err("hello", 127)  # not installed yet
    await sh("nix-env -iA nixos.hello")
    path = (await sh.out("which hello")).strip()
    assert path.startswith("/home/demo/.nix-profile/bin/")
    assert await sh.out(path) == "Hello, world!\n"
    await sh("nix build nixpkgs#hello")
    assert await sh.out("./result/bin/hello") == "Hello, world!\n"
    assert "No such file or directory" in await sh.err("/etc/nonexistent", 127)
    assert "No such file or directory" in await sh.err("./not-here", 127)


@terminal()
async def test_the_working_directory_follows_cd_and_relative_paths_use_it(sh):
    await sh.out("mkdir work")
    await sh.out("cd work")
    await sh.out("echo here > f.txt")
    assert await sh.out("pwd") == "/home/demo/work\n"
    assert await sh.out("cat /home/demo/work/f.txt") == "here\n"
    assert await sh.out("cat ../work/./f.txt") == "here\n"
    await sh.out("cd")
    assert await sh.out("pwd") == "/home/demo\n"
    assert "No such file or directory" in await sh.err("cd /nope", 1)


# -- the file system ------------------------------------------------------------------------
def fs_with(**kwargs):
    return VirtualFS(**kwargs)


def test_a_file_is_written_read_appended_and_overwritten():
    fs = fs_with()
    fs.write("/a", "hi")
    fs.write("/a", "yo", append=True)
    assert fs.read("/a") == "hiyo"
    fs.write("/a", "new")
    assert fs.read("/a") == "new" and fs.exists("/a") and not fs.is_dir("/a")


@pytest.mark.parametrize(
    "action,message",
    [
        (lambda fs: fs.read("/missing"), "No such file or directory"),
        (lambda fs: fs.read("/"), "Is a directory"),
        (lambda fs: fs.write("/no/parent", "x"), "No such file or directory"),
        (lambda fs: fs.mkdir("/"), "File exists"),
        (lambda fs: fs.remove("/missing"), "No such file or directory"),
        (lambda fs: fs.listdir("/missing"), "No such file or directory"),
        (lambda fs: fs.readlink("/"), "Invalid argument"),
    ],
)
def test_failures_say_what_a_real_tool_would(action, message):
    with pytest.raises(FsError, match=message):
        action(fs_with())


def test_a_file_cannot_grow_past_the_size_limit_even_by_appending():
    fs = fs_with(max_file_bytes=10)
    fs.write("/a", "x" * 10)
    with pytest.raises(FsError, match="File too large"):
        fs.write("/a", "x", append=True)
    with pytest.raises(FsError, match="File too large"):
        fs.write("/b", "é" * 6)  # 12 bytes: the limit counts UTF-8 bytes, not characters
    assert fs.read("/a") == "x" * 10 and not fs.exists("/b")


def test_the_number_of_files_a_user_may_make_is_limited():
    fs = fs_with(max_files=3)
    for name in ("/a", "/b", "/c"):
        fs.touch(name)
    assert fs.user_files == 3
    with pytest.raises(FsError, match="No space left on device"):
        fs.touch("/d")
    with pytest.raises(FsError, match="No space left on device"):
        fs.mkdir("/e")
    fs.remove("/a")
    fs.touch("/d")  # room again after a removal


def test_directories_are_made_one_level_or_with_parents_and_listed_sorted():
    fs = fs_with()
    fs.mkdir("/a")
    with pytest.raises(FsError, match="File exists"):
        fs.mkdir("/a")
    with pytest.raises(FsError, match="No such file or directory"):
        fs.mkdir("/x/y")
    fs.mkdir("/x/y/z", parents=True)
    fs.touch("/a/b")
    assert fs.listdir("/") == ["a", "x"] and fs.listdir("/a") == ["b"] and fs.is_dir("/x/y")


def test_a_directory_is_removed_only_recursively_and_the_root_never():
    fs = fs_with()
    fs.mkdir("/d/e", parents=True)
    fs.touch("/d/e/f")
    with pytest.raises(FsError, match="Is a directory"):
        fs.remove("/d")
    fs.remove("/d", recursive=True)
    assert not fs.exists("/d/e/f") and not fs.exists("/d")
    with pytest.raises(FsError, match="Permission denied"):
        fs.remove("/", recursive=True)


def test_a_symbolic_link_is_followed_when_reading_and_can_be_read_as_a_link():
    fs = fs_with()
    fs.write("/target", "payload")
    fs.symlink("/target", "/link")
    assert fs.readlink("/link") == "/target" and fs.read("/link") == "payload"
    fs.mkdir("/dir")
    fs.symlink("/dir", "/dlink")
    fs.write("/dlink/inside", "x")
    assert fs.read("/dir/inside") == "x" and fs.node("/link").kind == "link"


def test_a_loop_of_links_is_an_error_not_an_endless_search():
    fs = fs_with()
    fs.symlink("/b", "/a")
    fs.symlink("/a", "/b")
    with pytest.raises(FsError, match="Too many levels of symbolic links"):
        fs.read("/a")


def test_store_paths_and_their_parents_are_read_only():
    fs = fs_with()
    fs.add_readonly("/nix/store/hash-x", Node("file", "content", readonly=True))
    assert fs.read("/nix/store/hash-x") == "content"
    for action in (
        lambda: fs.write("/nix/store/hash-x", "no"),
        lambda: fs.remove("/nix/store/hash-x"),
        lambda: fs.touch("/nix/store/new"),
        lambda: fs.mkdir("/nix/store/dir"),
    ):
        with pytest.raises(FsError, match="Permission denied"):
            action()
    assert fs.user_files == 0  # nothing the machine provides is counted against the user


def test_join_makes_paths_absolute_and_folds_dots():
    assert join("/a/b", "../c") == "/a/c" and join("/a", "/x/./y") == "/x/y"
    assert join("/", "..") == "/" and join("/a", ".") == "/a" and join("/a", "b//c/") == "/a/b/c"
