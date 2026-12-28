"""Offline R source inspection. Synthetic snippets are parsed but never run."""

import shutil
import subprocess
import unittest
from unittest.mock import patch

from memomics.published_r import inspect_r


class ParserErrors(unittest.TestCase):
    def test_no_interpreter_no_fallback(self):
        with patch("memomics.published_r.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "Rscript"):
                inspect_r("stats::t.test(x, y)")

    def test_timeout_failure_and_invalid_transport(self):
        with patch("memomics.published_r.shutil.which", return_value="Rscript"), \
                patch("memomics.published_r.subprocess.run") as run:
            run.side_effect = subprocess.TimeoutExpired("Rscript", 8)
            with self.assertRaisesRegex(ValueError, "超时"):
                inspect_r("x <- 1")
            run.side_effect = None
            for result in [subprocess.CompletedProcess([], 1, b"DONE\n"),
                           subprocess.CompletedProcess([], 0, b"C2:\nDONE\n"),
                           subprocess.CompletedProcess([], 0, b"S78:\n")]:
                run.return_value = result
                with self.assertRaises(ValueError):
                    inspect_r("x <- 1")

    def test_invalid_input_never_launched(self):
        with patch("memomics.published_r.subprocess.run") as run:
            for code in ["", None, "x\0y", "x\x1ay", "x" * 131073]:
                with self.assertRaises(ValueError):
                    inspect_r(code)
            run.assert_not_called()


@unittest.skipUnless(shutil.which("Rscript"), "Rscript not installed")
class PublishedR(unittest.TestCase):
    def test_namespace_defaults_index_and_formula(self):
        self.assertEqual(inspect_r("""
            d <- utils::read.csv('demo.csv')
            d <- d[, c('读数', '组别', '批次')]
            fit <- lm(读数 ~ 组别 + 批次, data=d)
            print(summary(fit))
            res <- stats::t.test(d$读数 ~ d$组别, paired=FALSE)
            q <- stats::p.adjust(res$p.value, method='BH')
            print(q)
        """), ["utils::read.csv", "base::c", "stats::lm", "base::print", "base::summary",
               "stats::t.test", "stats::p.adjust"])

    def test_does_not_evaluate_or_attach_external_packages(self):
        result = inspect_r("""
            library(edgeR)
            a <- DGEList(counts=z)
            b <- calcNormFactors(a)
            c <- estimateDisp(b, design)
            fit <- edgeR::glmQLFit(c, design)
            print(edgeR::glmQLFTest(fit, coef=2))
            utils::read.csv("nonexistent.csv")
        """)
        self.assertIn("edgeR::DGEList", result)
        self.assertIn("edgeR::glmQLFTest", result)
        self.assertEqual(result[-1], "utils::read.csv")

    def test_collects_explicit_loads_only_after_success(self):
        packages = ["stats"]
        self.assertEqual(inspect_r("""
            library(edgeR)
            require("limma")
            library(package=edgeR)
            library(stats)
            utils::head(d)
        """, packages=packages), ["utils::head"])
        self.assertEqual(packages, ["stats", "edgeR", "limma"])
        with self.assertRaises(ValueError):
            inspect_r("library(ggplot2); unknown(x)", packages=packages)
        self.assertEqual(packages, ["stats", "edgeR", "limma"])

    def test_model_argument_matching_and_dispatch(self):
        calls = inspect_r("""
            stats::glm(y ~ x, "binomial", d)
            stats::glm(data=d, y ~ x, stats::poisson(link="log"))
            stats::glm(family=binomial(), y ~ x, d, na.action=stats::na.omit)
            stats::lm(formula=y ~ x, data=d)
            stats::model.matrix(~ 0 + condition, data=d)
            lme4::glmer(y ~ x + (1 | id), d, binomial())
            stats::t.test(x, y, paired=TRUE)
            stats::t.test(formula=y ~ group, data=d)
            stats::wilcox.test(y ~ group, data=d, exact=FALSE)
        """)
        self.assertEqual(calls, ["stats::glm", "stats::binomial", "stats::poisson", "stats::na.omit",
                                 "stats::lm", "stats::model.matrix", "lme4::glmer", "stats::t.test",
                                 "stats::wilcox.test"])
        for code in [
            'stats::glm(y ~ x, fam="my_custom_family")',
            'stats::glm(y ~ x, meth="my_custom_method")',
            'stats::glm(y ~ x, "my_custom_family", d)',
            'stats::glm(data=d, y ~ x, opaque)',
            'stats::glm(formula=y ~ x, "my_custom_family")',
            'stats::glm(y ~ x, binomial(), d, w, s, a, b, c, e, f, g, h, "custom")',
            'stats::glm(y ~ x, family=stats::binomial(link=custom))',
            'stats::glm(y ~ x, family=stats::binomial("custom"))',
            'stats::glm(y ~ x, family="binomial", family=custom)',
            'stats::glm(y ~ x, ...)', 'stats::glm(y ~ x, na.act=opaque)',
            'stats::lm(y ~ x, d, s, w, na, "my_custom_method")',
            'stats::lm(y ~ x, contrasts=list(group="custom"))',
            'stats::model.frame("y ~ custom(x)", d)',
            'lme4::glmer(y ~ x, d, custom)',
            'stats::t.test(x, y, method="custom")',
            'stats::t.test(x, y, meth="custom")',
            't.test.default <- custom; stats::t.test(x, y)',
            't.test.formula <- custom; stats::t.test(x ~ y)',
            'library <- custom; library(stats)',
            'ggplot2::geom_smooth(meth="custom")',
            'ggplot2::geom_smooth(method="lm", formula="y~custom(x)")',
            'ggplot2::geom_smooth(method="glm", method.args=list(family="custom"))',
            'ggplot2::stat_summary(fun.y=custom)',
        ]:
            with self.subTest(code=code), self.assertRaises(ValueError):
                inspect_r(code)

    def test_static_limma_contrasts_only(self):
        calls = inspect_r("""
            limma::makeContrasts(A - B, levels=design)
            limma::makeContrasts(treated_vs_control=treated-control, levels=design)
            limma::makeContrasts(contrasts="A - B", levels=design)
            limma::makeContrasts(contrasts=c("A-B", "B-C"), levels=design)
        """)
        self.assertEqual(calls, ["limma::makeContrasts", "base::c"])
        for arg in [
            'contrasts="custom_estimator(A, B)"', 'contrasts="A-B; custom(A)"',
            'contrasts=c("A-B", "custom(B)")', 'contrasts=txt',
            'contrasts=paste0("A", "-B")', 'contrasts=stats::median(x)',
            'con="custom(A)"', 'contrast_name=custom(A, B)', 'custom(A, B)',
            'contrasts="A~B"', 'A-B, contrasts="A-B"',
        ]:
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                inspect_r(f"limma::makeContrasts({arg}, levels=design)")

    def test_ggplot_layers_and_pipes(self):
        result = inspect_r("""
            library(ggplot2)
            d <- df |> dplyr::group_by(arm) |> dplyr::summarise(score = stats::median(y))
            p <- ggplot(d, aes(arm, score)) + geom_point() + theme_bw()
            p <- p + labs(title="x + y; source('not evaluated')\\n")
            ggsave("plot.svg", plot=p, width=89, units="mm")
        """)
        self.assertIn("ggplot2::geom_point", result)
        self.assertIn("stats::median", result)
        self.assertIn("dplyr::summarise", result)
        self.assertIn("ggplot2::ggsave", result)

    def test_manual_numeric_implementations_rejected(self):
        for bad in [
            "library(stats); avg <- sum(x) / length(x)",
            "stats::median(y); avg <- (x[1] + x[2]) / 2",
            "p <- 2 * stats::pt(-1, df=10)",
            "for(i in 1:10) out[i] <- x[i] * w[i]",
            "library(ggplot2); ggplot(d, aes(x, y + offset)) + geom_point()",
            "stats::lm(y ~ x + age, data=df); x <- y + age",
            "z <- function(x) x",
            r"z <- \(x) x",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                inspect_r(bad)

    def test_no_dynamic_or_unknown_exports(self):
        for bad in [
            "library(unknownPackage); foo(x)", "stats::unverified(x)",
            "stats:::t.test.default(x)", "t.test <- other; t.test(x)",
            "source('demo.R')", "library(stats); get('t.test')(x)",
            "eval(parse(text='a <- 1'))", "do.call('t.test', list(x, y))",
            "pkg$fit(x)", "stats::t.test(",
            "library(ggplot2, lib.loc='.')", "ggplot(df, aes(x))",
            "stats::aggregate(x, by=groups, FUN=custom)",
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                inspect_r(bad)

    def test_comments_and_literals_are_data(self):
        self.assertEqual(inspect_r("# t.test(x, y)\nmessage('p.adjust(x)')"), ["base::message"])
        self.assertEqual(inspect_r("x <- -1; y <- 1:5; z <- d[d$age > 0, ]"), [])

    def test_formula_and_callback_arguments_are_checked(self):
        calls = inspect_r("""
            form <- y ~ age + group
            fit <- glm(form, data=d, family=stats::binomial())
            aggregate(x, list(arm), FUN=stats::median)
            ggplot2::geom_smooth(method='lm', formula=y ~ x)
        """)
        self.assertEqual(calls, ["stats::glm", "stats::binomial", "stats::aggregate",
                                 "base::list", "stats::median", "ggplot2::geom_smooth", "stats::lm"])
        for code in [
            'lm("y ~ unregistered(x)")', 'form <- "y ~ x"; lm(form)',
            'glm(y ~ x, family="custom")', 'glm(y ~ x, method="custom")',
            'ggplot2::geom_smooth(method = custom)', 'aggregate(x, list(group), custom)',
        ]:
            with self.subTest(code=code), self.assertRaises(ValueError):
                inspect_r(code)


if __name__ == "__main__":
    unittest.main()
