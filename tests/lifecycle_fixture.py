from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from second_brain.core import storage



class LifecycleFixture(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = storage.initialize(Path(self.temp.name) / "Vault with spaces")
