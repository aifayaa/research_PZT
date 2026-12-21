args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 2) stop("Expected input.csv output.csv")
if (!requireNamespace("ordinal", quietly = TRUE)) stop("Install pinned ordinal package; see requirements-analysis.R")
if (packageVersion("ordinal") != package_version("2026.7-26")) stop("Expected ordinal 2026.7-26; record protocol amendment before upgrading")
d <- read.csv(args[1], stringsAsFactors = FALSE)
d$rating <- ordered(d$rating, levels = 1:6)
d$bucket <- factor(d$bucket, levels = c("strong", "low", "random"))
d$participant_id <- factor(d$participant_id)
d$pair_id <- factor(d$pair_id)
fit <- ordinal::clmm(rating ~ bucket + (1 | participant_id) + (1 | pair_id),
                     data = d, link = "logit", Hess = TRUE, nAGQ = 1,
                     control = ordinal::clmm.control(maxIter = 200, gradTol = 1e-5, innerCtrl = "giveError"))
print(summary(fit))
print(sessionInfo())
if (is.null(fit$optRes$convergence) || fit$optRes$convergence != 0) stop("Outer optimizer did not converge")
if (any(!is.finite(fit$gradient)) || max(abs(fit$gradient)) > 1e-3) stop("Nonconverged gradient")
covariance <- vcov(fit)
if (any(!is.finite(covariance)) || min(eigen(covariance, symmetric = TRUE)$values) <= 0) stop("Invalid covariance")
terms <- c("bucketlow", "bucketrandom")
# Strong is reference: negate each coefficient to obtain strong > control.
estimate <- -fit$beta[terms]
se <- sqrt(diag(covariance)[terms])
z <- estimate / se
result <- data.frame(contrast = c("strong_minus_low", "strong_minus_random"),
                     log_odds = estimate, standard_error = se,
                     lower_95 = estimate - 1.96 * se, upper_95 = estimate + 1.96 * se,
                     p_one_sided = pnorm(z, lower.tail = FALSE))
result$p_holm <- p.adjust(result$p_one_sided, method = "holm")
write.csv(result, args[2], row.names = FALSE)
