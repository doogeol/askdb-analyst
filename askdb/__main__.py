import sys

if sys.argv[1:2] == ["mcp"]:  # started once per question: without the rest of the command line's imports
    from .mcp_server import main

    main(sys.argv[2:])
else:
    from .cli import main

    main()
