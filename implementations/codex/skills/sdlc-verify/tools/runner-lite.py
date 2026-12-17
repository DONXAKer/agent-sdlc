"""Совместимый интерфейс механических операций Runner."""
import subprocess
import sys
import batch_ops
from batch_ops import run


def main():
    batch_ops.main(run=run)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
