"""What the commands stand on: the simulated packages, the reader of ``configuration.nix``,
and the machine with its generations and its store."""

import re

import pytest

from nixstudio.closure import parse_path_info, sample_json
from nixstudio.terminal import Machine, Universe
from nixstudio.terminal.nixos_config import DEFAULT_CONFIG, SERVICES, read_config
from nixstudio.terminal.universe import PACKAGES

STORE_PATH = re.compile(r"/nix/store/[0-9a-df-np-sv-z]{32}-[A-Za-z0-9+._?=-]+")


@pytest.fixture
def universe():
    return Universe()


# -- the packages ---------------------------------------------------------------------------
def test_there_are_thirty_packages_each_described_with_a_version_and_programs():
    assert len(PACKAGES) == 30 and len({p.attr for p in PACKAGES}) == 30
    for package in PACKAGES:
        assert package.version and package.description, package.attr
        assert isinstance(package.bins, tuple), package.attr


def test_a_package_is_found_by_attribute_by_full_name_and_by_program(universe):
    hello = universe.get("hello")
    assert hello is universe.find("hello") is universe.find("hello-2.12.1")
    assert universe.by_bin("hello") is hello
    assert universe.get("hello-2.12.1") is None  # get is by attribute only
    assert universe.find("nonesuch") is None and universe.by_bin("nonesuch") is None


def test_searching_needs_every_term_to_match_the_name_or_the_description_in_any_case(universe):
    assert [p.attr for p in universe.search(["cow"])] == ["cowsay"]
    assert [p.attr for p in universe.search(["GREETING", "program"])] == ["hello"]
    assert list(universe.search(["cow", "zzzz"])) == []
    assert len(universe.search([])) == 30  # nothing to match: everything


def test_a_package_with_a_sample_closure_has_exactly_the_closure_views_paths_and_sizes(universe):
    for attr, sample in (("hello", "hello"), ("python3", "python")):
        analysis = parse_path_info(sample_json(sample))
        mine = {pid: (path, size) for pid, path, size in universe.closure_paths(universe.get(attr))}
        assert mine == {p.id: (p.path, p.size) for p in analysis.packages.values()}


def test_a_closure_starts_with_the_package_and_every_path_looks_like_a_store_path(universe):
    for package in universe.packages:
        paths = universe.closure_paths(package)
        assert paths and paths[0][0].endswith(f"-{package.name}"), package.attr
        assert all(STORE_PATH.fullmatch(path) for _pid, path, _size in paths), package.attr
        assert all(size > 0 for _pid, _path, size in paths), package.attr


def test_store_paths_are_stable_between_machines_and_between_runs():
    first, second = Universe(), Universe()
    for attr in ("hello", "cowsay", "git"):
        package = first.get(attr)
        assert first.closure_paths(package) == second.closure_paths(second.get(attr))


def test_every_package_depends_on_the_c_library(universe):
    glibc = {pid for pid, _path, _size in universe.closure_paths(universe.get("glibc"))}
    for attr in ("cowsay", "vim", "git", "hello"):
        assert glibc <= {pid for pid, _p, _s in universe.closure_paths(universe.get(attr))}, attr


def test_a_fresh_machine_already_has_the_c_library_and_what_it_needs(universe):
    base = set(universe.base_ids())
    assert base == {pid for pid, _p, _s in universe.closure_paths(universe.get("glibc"))}
    assert Universe(()).base_ids() == ()


def test_running_a_program_does_something_for_two_of_them_and_is_honest_about_the_rest(universe):
    hello = universe.get("hello")
    assert universe.run(hello, "hello", []).stdout == "Hello, world!\n"
    assert universe.run(hello, "hello", ["--version"]).stdout == "hello (GNU Hello) 2.12.1\n"
    cow = universe.run(universe.get("cowsay"), "cowsay", ["moo"]).stdout
    assert "< moo >" in cow and "^__^" in cow
    vim = universe.get("vim")
    assert universe.run(vim, "vim", ["--version"]).stdout == f"vim ({vim.attr}) {vim.version}\n"
    assert "simulation: vim" in universe.run(vim, "vim", ["file.txt"]).stdout


# -- reading configuration.nix --------------------------------------------------------------
def test_the_default_configuration_reads_back_as_its_facts():
    facts = read_config(DEFAULT_CONFIG.replace("{hostname}", "nixos"))
    assert (facts.packages, facts.services, facts.hostname) == (("vim",), (), "nixos")


def test_packages_are_read_from_either_way_of_naming_them():
    with_pkgs = read_config("environment.systemPackages = with pkgs; [ vim git ];")
    prefixed = read_config("environment.systemPackages = [ pkgs.vim (pkgs.git) ];")
    assert with_pkgs.packages == prefixed.packages == ("vim", "git")


def test_a_list_may_span_lines_and_carry_comments_and_may_be_split_in_two():
    spread = read_config("environment.systemPackages = with pkgs; [\n  vim # an editor\n  git\n];")
    twice = read_config(
        "environment.systemPackages = with pkgs; [ vim ];"
        " environment.systemPackages = with pkgs; [ git ];"
    )
    assert spread.packages == twice.packages == ("vim", "git")


def test_a_service_is_on_only_when_it_is_enabled_and_comments_change_nothing():
    assert read_config("services.openssh.enable = true;").services == ("openssh",)
    assert read_config("services.openssh.enable = true; # trailing note").services == ("openssh",)
    assert read_config("# services.openssh.enable = true;").services == ()
    assert read_config("services.openssh.enable = false;").services == ()
    both = read_config("services.openssh.enable=true;services.nginx.enable = true;")
    assert both.services == ("openssh", "nginx")


def test_a_service_nix_does_not_know_is_still_reported_so_a_rebuild_can_refuse_it():
    assert read_config("services.nonesuch.enable = true;").services == ("nonesuch",)
    assert "nonesuch" not in SERVICES


def test_the_host_name_is_read_from_a_double_quoted_string():
    assert read_config('networking.hostName = "a-b";').hostname == "a-b"
    assert read_config("networking.hostName = 'x';").hostname is None
    assert read_config("nothing here").hostname is None


def test_every_known_service_names_the_unit_it_starts():
    assert SERVICES["openssh"] == "sshd" and all(SERVICES.values())


# -- the machine ----------------------------------------------------------------------------
def machine(**kwargs):
    return Machine(user="demo", hostname="nixos", universe=Universe(), **kwargs)


def test_a_fresh_machine_has_a_home_a_prompt_and_one_system_generation():
    m = machine()
    assert (m.cwd, m.mode, m.frames, m.repl) == ("/home/demo", "shell", [], None)
    assert m.prompt() == "[demo@nixos:~]$ "
    assert (m.system_current, [g.number for g in m.system]) == (1, [1])
    assert (m.profile_current, m.profile) == (0, [])
    assert m.fs.exists("/etc/nixos/configuration.nix") and m.fs.is_dir("/home/demo")


def test_the_configuration_starts_with_the_machines_own_host_name():
    m = machine()
    assert 'networking.hostName = "nixos";' in m.fs.read("/etc/nixos/configuration.nix")


def test_the_prompt_shows_the_directory_relative_to_home_and_the_machines_names():
    m = machine()
    m.fs.mkdir("/home/demo/work")
    m.cwd = "/home/demo/work"
    assert m.prompt() == "[demo@nixos:~/work]$ "
    m.cwd = "/etc"
    assert m.prompt() == "[demo@nixos:/etc]$ "
    m.hostname = "studio"
    assert m.prompt() == "[demo@studio:/etc]$ "


def test_the_clock_of_the_machine_moves_one_minute_per_reading_and_never_back():
    m = machine()
    first, second, third = m.timestamp(), m.timestamp(), m.timestamp()
    assert first < second < third  # the dates are ordered text, so they compare as time
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", first)
    assert second.endswith(":00") and (int(second[14:16]) - int(first[14:16])) % 60 == 1


def test_a_package_is_fetched_once_and_then_it_is_simply_there():
    m = machine()
    cow = m.universe.get("cowsay")
    first = m.fetch([cow])
    assert "will be fetched" in first and "copying path" in first
    assert m.fetch([cow]) == "" and m.fetch([]) == ""


def test_what_the_machine_brings_is_in_the_store_and_cannot_be_changed():
    m = machine()
    m.fetch([m.universe.get("hello")])
    package = next(n for n in m.fs.listdir("/nix/store") if n.endswith("-hello-2.12.1"))
    with pytest.raises(Exception, match="Is a directory"):
        m.fs.write(f"/nix/store/{package}", "x")
    for action in (
        lambda: m.fs.write(f"/nix/store/{package}/bin/hello", "x"),
        lambda: m.fs.remove(f"/nix/store/{package}", recursive=True),
        lambda: m.fs.touch(f"/nix/store/{package}/extra"),
    ):
        with pytest.raises(Exception, match="Permission denied"):
            action()


def test_a_new_system_generation_keeps_the_text_and_the_facts_it_was_made_from():
    m = machine()
    text = m.fs.read("/etc/nixos/configuration.nix") + "services.openssh.enable = true;\n"
    made = m.new_system_generation(text)
    assert (made.number, m.system_current) == (2, 2) and made.config == text
    assert made.facts.services == ("openssh",)
    assert [g.number for g in m.system] == [1, 2]


def test_the_system_path_depends_on_the_configuration_and_nothing_else():
    first, second = machine(), machine()
    text = first.fs.read("/etc/nixos/configuration.nix")
    assert first.system_path(text) == second.system_path(text)
    assert first.system_path(text) != first.system_path(text + "# changed\n")
    assert STORE_PATH.fullmatch(first.system_path(text))
    assert "nixos-system-nixos-" in first.system_path(text)


def test_limits_given_to_a_machine_apply_to_what_the_user_makes_not_to_the_machine_itself():
    m = machine(max_files=2, max_file_bytes=20)
    assert m.fs.user_files == 0  # the seeded home, config and readme are not the user's
    m.fs.touch("/home/demo/a")
    m.fs.touch("/home/demo/b")
    with pytest.raises(Exception, match="No space left on device"):
        m.fs.touch("/home/demo/c")
    with pytest.raises(Exception, match="File too large"):
        m.fs.write("/home/demo/a", "x" * 21)
    assert len(m.fs.read("/etc/nixos/configuration.nix")) > 20  # seeded content is bigger, fine
