#!/usr/bin/env python3
"""
Finding the right GPIO device on a Raspberry Pi 5.

On a Raspberry Pi 5 the pins on the 40-pin header belong to a separate
chip called RP1. Linux shows each GPIO chip as a numbered device:
/dev/gpiochip0, /dev/gpiochip4, /dev/gpiochip15 and so on. The number
given to the RP1 has changed more than once with operating system
updates (4, then 0, then 15 on at least one kernel).

The gpiozero library (version 2.0.1) looks for the RP1 at a fixed
number, 4, even when it is told to use another. When the number moves,
gpiozero cannot open the header pins and Interlocutor stops at start-up
with:

    PinFactoryFallback: Falling back from lgpio: 'can not open gpiochip'
    RuntimeError: Cannot determine SOC peripheral base address

The number moves but the chip's label does not: the RP1 is always
labelled "pinctrl-rp1". So this module finds the chip by its label and
tells gpiozero which number to use.

On anything that is not a Raspberry Pi 5 (an older Raspberry Pi, a
laptop) no chip has that label, and nothing is changed.
"""

import glob
import os
from typing import Optional

RASPBERRY_PI_5_HEADER_LABEL = "pinctrl-rp1"
GPIO_DEVICE_PREFIX = "/dev/gpiochip"


def find_gpio_chip_by_label(label: str, lgpio_module=None, device_paths=None) -> Optional[int]:
    """
    Return the number of the GPIO chip with this label, or None if
    there is no such chip (or the lgpio library is not installed).

    lgpio_module and device_paths exist so that tests can stand in for
    real hardware.
    """
    if lgpio_module is None:
        try:
            import lgpio as lgpio_module
        except ImportError:
            return None
    if device_paths is None:
        device_paths = glob.glob(GPIO_DEVICE_PREFIX + "[0-9]*")

    chip_numbers = sorted(int(path[len(GPIO_DEVICE_PREFIX):]) for path in device_paths)
    for chip_number in chip_numbers:
        try:
            handle = lgpio_module.gpiochip_open(chip_number)
        except Exception:
            continue        # not ours to open, or not there any more
        try:
            _status, _line_count, _name, chip_label = lgpio_module.gpio_get_chip_info(handle)
        except Exception:
            continue
        finally:
            lgpio_module.gpiochip_close(handle)
        if chip_label == label:
            return chip_number
    return None


def make_pin_factory_for_chip(chip_number: int):
    """
    Build a gpiozero pin factory that uses exactly this GPIO chip.

    gpiozero's own LGPIOFactory cannot be trusted to do that. Version
    2.0.1 accepts a chip number and then ignores it, always choosing
    chip 4 on a Raspberry Pi 5. So this is LGPIOFactory with one
    difference: it opens the chip it is told to open.
    """
    import lgpio
    from gpiozero.pins.lgpio import LGPIOFactory, LGPIOPin

    class ChosenChipFactory(LGPIOFactory):
        def __init__(self, chip):
            # Run the set-up of LGPIOFactory's parent class, but not
            # LGPIOFactory's own, because that is where the wrong chip
            # is chosen. The three lines after it are what
            # LGPIOFactory's own set-up does, with our chip number.
            super(LGPIOFactory, self).__init__()
            self._handle = lgpio.gpiochip_open(chip)
            self._chip = chip
            self.pin_class = LGPIOPin

    return ChosenChipFactory(chip_number)


def use_raspberry_pi_5_header_pins() -> Optional[int]:
    """
    If this is a Raspberry Pi 5, point gpiozero at the header pins,
    whatever number the operating system has given them. Call this
    before creating any gpiozero Button or LED.

    Returns the chip number used, or None if nothing was changed.
    """
    if os.environ.get("GPIOZERO_PIN_FACTORY"):
        # The operator has chosen how GPIO is done (for example "mock"
        # on a computer with no GPIO pins). Leave that choice alone.
        return None

    chip_number = find_gpio_chip_by_label(RASPBERRY_PI_5_HEADER_LABEL)
    if chip_number is None:
        return None

    try:
        from gpiozero import Device
        Device.pin_factory = make_pin_factory_for_chip(chip_number)
    except Exception as e:
        print(f"⚠ Found the Raspberry Pi 5 header pins on {GPIO_DEVICE_PREFIX}{chip_number} "
              f"but could not tell gpiozero to use them: {e}")
        return None

    print(f"✓ Raspberry Pi 5: using the header pins on {GPIO_DEVICE_PREFIX}{chip_number}")
    return chip_number
