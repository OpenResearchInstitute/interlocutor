#!/usr/bin/env python3
"""
Tests for finding the Raspberry Pi 5 header pins by label.

Run with:  python3 -m pytest test_gpio_setup.py -v

No Raspberry Pi is needed: a stand-in plays the part of the lgpio library.
"""

from gpio_setup import (
    GPIO_DEVICE_PREFIX, RASPBERRY_PI_5_HEADER_LABEL,
    find_gpio_chip_by_label, use_raspberry_pi_5_header_pins,
)


class PretendLgpio:
    """Behaves like the parts of lgpio that gpio_setup uses."""

    def __init__(self, labels_by_chip_number, unopenable=()):
        self.labels = labels_by_chip_number
        self.unopenable = set(unopenable)
        self.open_handles = set()

    def gpiochip_open(self, chip_number):
        if chip_number in self.unopenable or chip_number not in self.labels:
            raise RuntimeError("can not open gpiochip")
        self.open_handles.add(chip_number)
        return chip_number

    def gpio_get_chip_info(self, handle):
        return [0, 54, f"gpiochip{handle}", self.labels[handle]]

    def gpiochip_close(self, handle):
        self.open_handles.discard(handle)


def paths(*chip_numbers):
    return [f"{GPIO_DEVICE_PREFIX}{n}" for n in chip_numbers]


# The chips a Raspberry Pi 5 reported on 8 December 2026, after an
# operating system update moved the header pins to number 15.
PI_5_AFTER_UPDATE = {
    11: "gpio-brcmstb@107d517c00",
    12: "gpio-brcmstb@107d517c20",
    13: "gpio-brcmstb@107d508500",
    14: "gpio-brcmstb@107d508520",
    15: "pinctrl-rp1",
}


def test_finds_header_pins_wherever_they_are_numbered():
    for header_number in (0, 4, 15):
        labels = {10: "gpio-brcmstb@107d508500", 11: "gpio-brcmstb@107d508520",
                  header_number: "pinctrl-rp1"}
        lgpio = PretendLgpio(labels)
        found = find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL, lgpio, paths(*labels))
        assert found == header_number


def test_finds_header_pins_on_the_pi_that_showed_the_problem():
    lgpio = PretendLgpio(PI_5_AFTER_UPDATE)
    found = find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL, lgpio, paths(*PI_5_AFTER_UPDATE))
    assert found == 15
    assert lgpio.open_handles == set()          # every chip opened was closed again


def test_older_raspberry_pi_is_left_alone():
    labels = {0: "pinctrl-bcm2711", 1: "raspberrypi-exp-gpio"}
    lgpio = PretendLgpio(labels)
    assert find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL, lgpio, paths(0, 1)) is None


def test_computer_with_no_gpio_chips_is_left_alone():
    assert find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL, PretendLgpio({}), []) is None


def test_a_chip_that_cannot_be_opened_is_skipped():
    lgpio = PretendLgpio(PI_5_AFTER_UPDATE, unopenable=[11, 13])
    found = find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL, lgpio, paths(*PI_5_AFTER_UPDATE))
    assert found == 15


def test_operators_own_choice_of_pin_factory_is_respected(monkeypatch):
    monkeypatch.setenv("GPIOZERO_PIN_FACTORY", "mock")
    assert use_raspberry_pi_5_header_pins() is None
