"""
runserver.py

Starts the Labs at Yale Application server. Handles command-line argument
parsing, port validation, and checks for the existence of the database file
before launching the Flask app.
"""
import argparse
import os
import sys
from sys import stderr
from . import create_app
# import ssl
# ssl._create_default_https_context = ssl._create_stdlib_context

DB_PATH = "labsatyale.sqlite"

def parse_arguments():
    """
    Parse command-line arguments for the server.

    Returns:
        argparse.Namespace: Parsed arguments including the server port.
    """
    parser = argparse.ArgumentParser(
        prog = 'runserver.py',
        description = 'The Labs at Yale Application Server',
        allow_abbrev=False
    )

    parser.add_argument(
        "port",
        metavar="port",
        type=int,
        help= "the port at which the server should listen")

    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")

    return args


def check_database():
    """

    Checks the database labsatyale.sqlite in the root directory and is accessible.

    """
    if not os.path.exists(DB_PATH):
        print(f"Database '{DB_PATH}' does not exist", file=stderr)
        sys.exit(1)
    if not os.access(DB_PATH, os.R_OK):
        print(f"Database '{DB_PATH}' not accessible", file=stderr)
        sys.exit(1)

def main():
    """
        Parses the arguments and run the server on the specified port
    """
    args = parse_arguments()
    check_database()
    try:
        app = create_app()
        app.run(host='0.0.0.0', port=int(args.port))
        # app.run(host='0.0.0.0', port=args.port)
    except OSError as ex:
        print(ex, file=stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
