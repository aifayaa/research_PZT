# Optional secondary ordinal mixed model runtime. Primary/bootstrap uses Python.
# Install in a project-specific R library, not a shared system library.
dir.create("output_experiment/R-library", recursive = TRUE, showWarnings = FALSE)
.libPaths(c(normalizePath("output_experiment/R-library"), .libPaths()))
install.packages(c("https://cran.r-project.org/src/contrib/ucminf_1.2.3.tar.gz",
                   "https://cran.r-project.org/src/contrib/numDeriv_2016.8-1.1.tar.gz"), repos = NULL, type = "source")
install.packages("https://cran.r-project.org/src/contrib/ordinal_2026.7-26.tar.gz", repos = NULL, type = "source")
if (packageVersion("ordinal") != package_version("2026.7-26")) stop("Incorrect ordinal version")
if (packageVersion("ucminf") != package_version("1.2.3") || packageVersion("numDeriv") != package_version("2016.8-1.1")) stop("Incorrect ordinal dependency version")
# Record sessionInfo() with each fit; no ordinal inference if missing/nonconverged.
