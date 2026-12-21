args <- commandArgs(trailingOnly=TRUE)
if (length(args) != 2) stop("Expected input.csv output.csv")
if (!requireNamespace("ordinal", quietly=TRUE)) stop("Install pinned analysis dependencies")
if (packageVersion("ordinal") != package_version("2026.7-26")) stop("Expected ordinal 2026.7-26")
d <- read.csv(args[1], stringsAsFactors=FALSE, na.strings="")
d$rating <- ordered(d$rating, levels=1:6)
for (key in c("participant_id","pair_id","occupation","professional","training","familiarity_source","familiarity_target")) d[[key]] <- factor(d[[key]])
predictors <- list(occupation="occupation", professional="professional", professional_years="professional_years", regular_years="regular_years", home_preparations="home_preparations", professional_days="professional_days", training="training", self_skill="self_skill", familiarity=c("familiarity_source","familiarity_target"))
results <- lapply(predictors, function(keys) {
  x <- droplevels(d[complete.cases(d[,c("rating","distance","participant_id","pair_id",keys)]),])
  base <- list(participants=length(unique(x$participant_id)), pairs=length(unique(x$pair_id)), ratings=nrow(x), omitted_ratings=nrow(d)-nrow(x), terms=keys)
  if (base$participants < 5 || base$pairs < 3 || length(unique(x$rating)) < 2 || any(sapply(x[,keys,drop=FALSE],function(v) length(unique(v))<2))) return(c(base,list(status="INSUFFICIENT_VARIATION")))
  warnings <- character()
  fit <- tryCatch(withCallingHandlers(ordinal::clmm(as.formula(paste("rating ~ distance +",paste(keys,collapse=" + "),"+ (1 | participant_id) + (1 | pair_id)")), data=x, link="logit", Hess=TRUE, nAGQ=1, control=ordinal::clmm.control(maxIter=200,gradTol=1e-5,innerCtrl="giveError")), warning=function(w){warnings<<-c(warnings,conditionMessage(w));invokeRestart("muffleWarning")}),error=function(e)e)
  if (inherits(fit,"error")) return(c(base,list(status="FAILED_FIT",reason=conditionMessage(fit))))
  cov <- tryCatch(vcov(fit),error=function(e)NULL)
  if (length(warnings) || is.null(fit$optRes$convergence) || fit$optRes$convergence!=0 || !length(fit$gradient) || any(!is.finite(fit$gradient)) || max(abs(fit$gradient))>1e-3 || is.null(cov) || any(!is.finite(cov)) || min(eigen(cov,symmetric=TRUE)$values)<=0) return(c(base,list(status="NONCONVERGED_OR_WARNING",warnings=warnings)))
  beta <- fit$beta
  se <- sqrt(diag(cov)[names(beta)])
  c(base,list(status="FIT_COMPLETED", coefficients=data.frame(term=names(beta),log_odds=unname(beta),standard_error=unname(se),lower_95=unname(beta-1.96*se),upper_95=unname(beta+1.96*se)),non_claim="Convergence does not establish proportional odds; inspect assumptions before interpretation"))
})
flat <- lapply(names(results), function(name) {
  r <- results[[name]]
  coefficients <- r$coefficients
  if (is.null(coefficients)) coefficients <- data.frame(term=NA,log_odds=NA,standard_error=NA,lower_95=NA,upper_95=NA)
  cbind(data.frame(model=name,status=r$status,participants=r$participants,pairs=r$pairs,ratings=r$ratings,omitted_ratings=r$omitted_ratings,diagnostic=paste(c(r$reason,r$warnings,r$non_claim),collapse="; ")),coefficients)
})
write.csv(do.call(rbind,flat),args[2],row.names=FALSE,na="")
print(sessionInfo())
