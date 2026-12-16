import os
import sys

# The module's package lives beside this folder, not in the installed library.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
