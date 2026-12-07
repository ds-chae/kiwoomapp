"""Drive a ULN2003 stepper motor using four BCM pin numbers."""

import argparse
from contextlib import closing

from chat_client import StepperMotor

TEST_PHASE_SECONDS = 0.020


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for index in range(1, 5):
        parser.add_argument(f"p{index}", type=int, choices=range(28), metavar=f"p{index}",
                            help=f"BCM GPIO number (0-27) connected to IN{index}")
    parser.add_argument("step", type=int, help="Signed full steps (positive forward, negative reverse)")
    args = parser.parse_args()
    pins = (args.p1, args.p2, args.p3, args.p4)
    if len(set(pins)) != len(pins):
        parser.error("p1, p2, p3 and p4 must be distinct")
    if args.step == 0:
        print("0 steps")
        return

    try:
        with closing(StepperMotor(pins)) as motor:
            motor.move(args.step, phase_seconds=TEST_PHASE_SECONDS)
    except KeyboardInterrupt:
        parser.exit(130, "Motor movement interrupted\n")
    print(f"{args.step:+d} steps completed")


if __name__ == "__main__":
    main()
