"""Independent numerical check with base R. Uses only synthetic fixtures."""
import csv
import importlib.util
import io
import shutil
import subprocess
import unittest

from memomics.study_review import review


# R uses its own t-test and interval functions. Keep the order explicit in
# either language so a change of sign, reference or confidence level fails.
R_CASES = """
options(digits=17)
compare <- function(label, a, b, paired) {
  fit <- stats::t.test(b, a, paired=paired, var.equal=FALSE,
                       conf.level=0.95, alternative="two.sided")
  estimate <- if (paired) fit$estimate else diff(rev(fit$estimate))
  cat(label, estimate, fit$conf.int[1], fit$conf.int[2], fit$p.value,
      fit$parameter, sep=",")
  cat("\\n")
}
compare("paired", c(2.3,4.1,3.2,1.8,2.6,4.0), c(3.4,3.7,4.3,2.5,3.9,4.9), TRUE)
compare("independent", c(1,3,5,8,9), c(3,5,8,10,14,21), FALSE)
compare("influential", c(4,5,6,7,8), c(2,3,4,5,40), FALSE)
"""


@unittest.skipUnless(shutil.which("Rscript"), "independent R reference unavailable")
@unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("scipy"),
                     "requires NumPy and SciPy")
class IndependentReferenceTest(unittest.TestCase):
    def test_base_r_parity(self):
        output = subprocess.run(
            ["Rscript", "--vanilla", "-"], input=R_CASES, text=True,
            capture_output=True, timeout=30, check=True,
        )
        expected = {k: list(map(float, values))
                    for k, *values in csv.reader(io.StringIO(output.stdout)) if k}
        cases = {
            "paired": ([2.3, 4.1, 3.2, 1.8, 2.6, 4.0], [3.4, 3.7, 4.3, 2.5, 3.9, 4.9]),
            "independent": ([1, 3, 5, 8, 9], [3, 5, 8, 10, 14, 21]),
            "influential": ([4, 5, 6, 7, 8], [2, 3, 4, 5, 40]),
        }
        fields = ("difference", "ci_low", "ci_high", "p_value", "df")
        self.assertEqual(set(expected), set(cases))
        for name, (a, b) in cases.items():
            with self.subTest(name=name):
                paired = name == "paired"
                rows = [dict(unit=f"u{i}", value=str(v), arm="A", batch="") for i, v in enumerate(a)]
                # Reverse only the second arm. Pairing by row position would fail.
                rows.extend(dict(unit=f"{'u' if paired else 'v'}{i}", value=str(b[i]), arm="B", batch="")
                            for i in reversed(range(len(b))))
                report = review(dict(design="paired" if paired else "independent", rows=rows))
                self.assertEqual(len(expected[name]), len(fields))
                for field, ref in zip(fields, expected[name]):
                    self.assertAlmostEqual(report["result"][field], ref, delta=1e-10, msg=field)
                if name == "influential":
                    check = report["result"]["sensitivity"]
                    self.assertEqual((check["tested"], check["changed"]), (10, 1))
                    self.assertEqual((check["min"], check["max"]), (-2.5, 7))
