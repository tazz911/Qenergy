import pytest

from energyiq_ai.data import prepare_readings
from energyiq_ai.simulate import simulate_readings, simulate_building


@pytest.fixture(scope="session")
def sim():
    df, truth = simulate_readings()
    return prepare_readings(df), truth


@pytest.fixture(scope="session")
def clean():
    df, _ = simulate_readings(inject_faults=False)
    return prepare_readings(df)


@pytest.fixture(scope="session")
def building():
    return simulate_building()
