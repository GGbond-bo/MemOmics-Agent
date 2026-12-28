"""Execution-environment checks for the package-only source inspectors.

Only pass the inspectors' normalized API names and import roots. These preambles travel with
the reviewed code, so the lookup happens in its actual interpreter/kernel.
They verify installed metadata and API availability, not successful execution,
the contents of every package file, or the validity of the study design.
"""

from __future__ import annotations

import json
import re

from .published_r import _DISPATCH_NAMES


# The distributions owning public Python import roots may have different names.
_DISTRIBUTIONS = {
    'numpy': 'numpy', 'scipy': 'scipy', 'pandas': 'pandas',
    'statsmodels': 'statsmodels', 'anndata': 'anndata', 'scanpy': 'scanpy',
    'sklearn': 'scikit-learn', 'umap': 'umap-learn',
    'matplotlib': 'matplotlib', 'seaborn': 'seaborn',
}
_PY_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+')
_R_PACKAGE = re.compile(r'[A-Za-z][A-Za-z0-9.]*')
_R_NAME = re.compile(_R_PACKAGE.pattern + r'::[A-Za-z.][A-Za-z0-9_.]*')


def python_prelude(calls: list[str], *, packages=()) -> str:
    """Return a newline-terminated preamble, or nothing for pure glue."""
    plan = {}
    for root in packages:
        if root == 'importlib':
            continue
        if not isinstance(root, str) or root not in _DISTRIBUTIONS:
            raise ValueError("分析包尚未登记发行名称，请先核实来源。")
        plan.setdefault((root, _DISTRIBUTIONS[root]), [])
    for name in calls:
        if not isinstance(name, str) or not _PY_NAME.fullmatch(name):
            raise ValueError("无效的 Python 包函数路径。")
        if name == 'importlib.metadata.version':
            continue  # A standard-library query, not a third-party algorithm.
        root = name.split('.')[0]
        if root not in _DISTRIBUTIONS:
            raise ValueError("分析包尚未登记发行名称，请先核实来源。")
        plan.setdefault((root, _DISTRIBUTIONS[root]), []).append(name)
    if not plan:
        return ''
    return _PYTHON.replace('_MM_PLAN_', repr([(root, dist, tuple(dict.fromkeys(names)))
                                               for (root, dist), names in plan.items()]))


_PYTHON = '''if "__memomics_verify_packages" in globals():
    raise RuntimeError("MemOmics package check name already in use")
def __memomics_verify_packages():
    import importlib.metadata as md, importlib.util, importlib, site, sysconfig, sys, json, re
    from pathlib import Path
    roots = {Path(p).resolve() for p in (sysconfig.get_path("purelib"), sysconfig.get_path("platlib"),
                                          *site.getsitepackages(), site.getusersitepackages()) if p}
    records = []
    for root, dist, names in _MM_PLAN_:
        try:
            meta = md.distribution(dist)
            version = meta.version
            if meta.metadata["Name"].lower().replace("_", "-") != dist:
                raise ValueError()
            if not re.fullmatch(r"[0-9]+(?:[.][0-9]+)*(?:[.]post[0-9]+)?", version):
                raise ValueError()
            direct = json.loads(meta.read_text("direct_url.json") or "{}")
            if direct and ("dir_info" in direct or "vcs_info" in direct or
                           not direct.get("url", "").startswith("https://files.pythonhosted.org/")):
                raise ValueError()
            folder = Path(meta.locate_file("")).resolve(strict=True)
            init = root + "/__init__.py"
            expected = folder / init
            if (folder not in roots or folder == Path.cwd().resolve() or
                expected.resolve(strict=True) != expected or
                not any(p.as_posix() == init for p in (meta.files or ()))):
                raise ValueError()
            spec = importlib.util.find_spec(root)
            if spec is None or Path(spec.origin).resolve(strict=True) != expected:
                raise ValueError()
            package = importlib.import_module(root)
            if Path(package.__file__).resolve(strict=True) != expected:
                raise ValueError()
            if str(getattr(package, "__version__", version)) != version:
                raise ValueError()
            for name in names:
                obj = package
                prefix = root
                for part in name.split(".")[1:]:
                    prefix += "." + part
                    try:
                        obj = getattr(obj, part)
                    except AttributeError:
                        obj = importlib.import_module(prefix)
                    if isinstance(obj, type(sys)) and not Path(obj.__file__).resolve(strict=True).is_relative_to(folder / root):
                        raise ValueError()
                if not callable(obj):
                    raise ValueError()
                # A previous kernel cell may have replaced an exported function.
                # NumPy method descriptors identify their class, not a module.
                owner = getattr(obj, "__module__", None) or getattr(getattr(obj, "__objclass__", None), "__module__", "")
                owner_root = owner.split(".")[0]
                if owner_root != root and not (name == "scanpy.read_h5ad" and owner_root == "anndata"):
                    raise ValueError()
                if not Path(sys.modules[owner].__file__).resolve(strict=True).is_relative_to(folder / owner_root):
                    raise ValueError()
            records.append(dist + "==" + version + " -> " + (", ".join(names) or "import only"))
        except Exception:
            raise RuntimeError("MemOmics: verify installed release, module origin, version and public API for " + dist + " before analysis") from None
    print("[MemOmics] installed versions / planned APIs: " + " | ".join(records))
try:
    __memomics_verify_packages()
finally:
    del __memomics_verify_packages
'''


def r_prelude(calls: list[str], *, packages=()) -> str:
    """Validate installed R namespaces, including the embedded base namespace."""
    for name in calls:
        if not isinstance(name, str) or not _R_NAME.fullmatch(name):
            raise ValueError("无效的 R 包函数路径。")
    loads = {}
    for pkg in packages:
        if not isinstance(pkg, str) or not _R_PACKAGE.fullmatch(pkg):
            raise ValueError("无效的 R 包名称。")
        loads[pkg] = None
    if not calls and not loads:
        return ''
    names = ','.join(map(json.dumps, dict.fromkeys(calls)))
    dispatch = ','.join(map(json.dumps, sorted(_DISPATCH_NAMES)))
    return (_R.replace('_MM_PLAN_', names)
            .replace('_MM_LOAD_', ','.join(map(json.dumps, loads)))
            .replace('_MM_DISPATCH_', dispatch))


# Avoid invoking a possibly masked :: or { to enter the isolated preflight.
_R = r'''evalq({
    planned <- c(_MM_PLAN_)
    pkgs <- sub("::.*", "", planned)
    versions <- character()
    norm <- function(path) normalizePath(path, winslash="/", mustWork=TRUE)
    conflict <- function() stop("MemOmics: conflicting function or active binding, use a clean R session", call.=FALSE)
    dispatch <- c(_MM_DISPATCH_)
    # S3 dispatch can choose a global method even for a namespace-qualified
    # generic. Inspect names first, never enumerate the values of user data.
    globals <- ls(envir=.GlobalEnv, all.names=TRUE)
    prefixes <- paste0(unique(c(sub("^.*::", "", planned), dispatch, "Ops", "Math", "Summary")), ".")
    for (key in globals) {
        if (key %in% dispatch || any(startsWith(key, prefixes))) {
            if (bindingIsActive(key, .GlobalEnv) ||
                exists(key, envir=.GlobalEnv, mode="function", inherits=FALSE)) conflict()
        }
    }
    check_binding <- function(fun, exported, pkg) {
        # Only compare the search path for attached packages. A later library()
        # can put a newly attached package ahead of existing package bindings.
        attached <- paste0("package:", pkg) %in% search()
        env <- .GlobalEnv
        while (!identical(env, emptyenv())) {
            if (exists(fun, envir=env, inherits=FALSE)) {
                if (bindingIsActive(fun, env)) conflict()
                if (exists(fun, envir=env, mode="function", inherits=FALSE)) {
                    if (!identical(get(fun, envir=env, mode="function", inherits=FALSE), exported)) conflict()
                    break
                }
            }
            if (!attached) break
            env <- parent.env(env)
        }
    }
    check_binding("library", library, "base")
    check_binding("require", require, "base")
    loads <- c(_MM_LOAD_)
    for (pkg in unique(c(loads, pkgs))) {
        entries <- planned[pkgs == pkg]
        message <- paste0("MemOmics: verify installed release, namespace, version and exported API for ", pkg, " before analysis")
        version <- tryCatch(suppressWarnings(suppressPackageStartupMessages({
            path <- norm(find.package(pkg))
            if (!(dirname(path) %in% norm(.libPaths())) || dirname(path) == norm(getwd()) ||
                basename(path) != pkg || !file.exists(file.path(path, "Meta", "package.rds"))) stop(message)
            desc <- read.dcf(file.path(path, "DESCRIPTION"), fields=c("Package", "Version", "Priority", "RemoteType"))
            ver <- desc[1L, "Version"]
            if (desc[1L, "Package"] != pkg || !grepl("^[0-9]+([.-][0-9]+)+$", ver) ||
                !is.na(desc[1L, "RemoteType"]) && !desc[1L, "RemoteType"] %in% c("cran", "bioc")) stop(message)
            if (pkg %in% c("base", "stats", "graphics", "grDevices", "tools", "utils", "methods") &&
                dirname(path) != norm(.Library)) stop(message)
            ns <- asNamespace(pkg)
            if (pkg != "base" && norm(getNamespaceInfo(ns, "path")) != path) stop(message)
            # Namespace metadata may preserve a release hyphen (e.g. survival 3.8-6).
            if (as.character(package_version(getNamespaceVersion(ns))) != as.character(package_version(ver))) stop(message)
            for (fun in sub("^.*::", "", entries)) {
                exported <- getExportedValue(ns, fun)
                if (!is.function(exported)) stop(message)
                check_binding(fun, exported, pkg)
            }
            ver
        })), error=function(e) stop(message, call.=FALSE))
        detail <- if (length(entries)) paste(entries, collapse=", ") else "load only"
        versions <- c(versions, paste0(pkg, "==", version, " -> ", detail))
    }
    cat("[MemOmics] installed versions / planned APIs: ", paste(versions, collapse=" | "), "\n", sep="")
}, envir=new.env(parent=baseenv()))
'''
