"""People who join at the same time never exceed the number of the invitation.

Each person is a process with an app and a database connection of its own, as
the gunicorn workers have. The accounts are counted where they are made.
"""

import signal

import pytest

from tests import invite_race

ROUNDS = 6
PEOPLE = 4
PROCESSES = 6


@pytest.mark.parametrize("journal_mode", ["WAL", "DELETE"])
def test_processes_never_exceed_the_number_of_people(journal_mode):
    result = invite_race.run(
        ROUNDS, journal_mode, processes=PROCESSES, max_people=PEOPLE
    )

    assert result["exit_codes"] == [0] * PROCESSES
    assert result["journal"] == journal_mode.lower()
    # Each invitation is full, with no lost place and no reservation left.
    assert result["people"] == result["places"] == [PEOPLE] * ROUNDS
    assert result["accounts"] == ROUNDS * PEOPLE * len(invite_race.SERVER_TYPES)
    assert result["full"] == ROUNDS
    assert result["reserved"] == 0
    # And the people did not wait for each other.
    assert result["rounds_with_people_at_the_same_time"] > 0


def test_a_process_that_dies_keeps_its_reservation_only_for_some_time():
    result = invite_race.run(1, "WAL", processes=4, max_people=4, fail_rate=0, dies={0})

    assert result["exit_codes"] == [-signal.SIGKILL, 0, 0, 0]
    assert result["people"] == result["places"] == [3]
    assert result["reserved"] == 1
