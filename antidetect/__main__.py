from antidetect.cli import Cli


def main():
    """
    Run the command line.
    """
    Cli().run()


def main_gui():
    """
    Open the GUI of a shortcut, in a window of its own when pywebview is installed.
    """
    Cli().run(['gui', '--native'] if Cli.is_native_available() else ['gui'])


if __name__ == '__main__':
    main()
