import sys
from runner import main
from adapter import CRMError

if __name__=='__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (ValueError, CRMError, OSError) as err:
        sys.exit(str(err))
