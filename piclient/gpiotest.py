#!/usr/bin/python3
"""Set one BCM GPIO output and leave it at the selected level."""

import argparse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pin", type=int, choices=range(28), metavar="PIN",
                        help="BCM GPIO number (0-27)")
    parser.add_argument("state", choices=("on", "off"), help="Set the output HIGH or LOW")
    args = parser.parse_args()

    from RPi import GPIO

    try:
        GPIO.setmode(GPIO.BCM)
        level = GPIO.HIGH if args.state == "on" else GPIO.LOW
        GPIO.setup(args.pin, GPIO.OUT, initial=level)
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"gpiotest: {exc}\n")
    print(f"GPIO {args.pin}: {'HIGH' if args.state == 'on' else 'LOW'}")


if __name__ == "__main__":
    main()
