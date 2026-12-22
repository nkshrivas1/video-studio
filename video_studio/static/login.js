(() => {
  const params = new URLSearchParams(window.location.search);
  const nextUrl = params.get("next") || "/dashboard";
  const safeNext = nextUrl.startsWith("/") && !nextUrl.startsWith("//") ? nextUrl : "/dashboard";

  const authTitle = document.getElementById("authTitle");
  const authSubtitle = document.getElementById("authSubtitle");
  const authTabs = document.getElementById("authTabs");
  const tabLogin = document.getElementById("tabLogin");
  const tabSignup = document.getElementById("tabSignup");

  const loginForm = document.getElementById("loginForm");
  const signupForm = document.getElementById("signupForm");
  const otpForm = document.getElementById("otpForm");
  const forgotForm = document.getElementById("forgotForm");
  const resetForm = document.getElementById("resetForm");

  const authError = document.getElementById("authError");
  const signupError = document.getElementById("signupError");
  const otpError = document.getElementById("otpError");
  const forgotError = document.getElementById("forgotError");
  const resetError = document.getElementById("resetError");

  const otpNotice = document.getElementById("otpNotice");
  const resetNotice = document.getElementById("resetNotice");
  const otpBoxes = Array.from(document.querySelectorAll(".otp-box"));
  const resendOtpBtn = document.getElementById("resendOtpBtn");

  const loginSubmit = document.getElementById("loginSubmit");
  const signupSubmit = document.getElementById("signupSubmit");
  const otpSubmit = document.getElementById("otpSubmit");
  const forgotSubmit = document.getElementById("forgotSubmit");
  const resetSubmit = document.getElementById("resetSubmit");

  const signupPassword = document.getElementById("signupPassword");
  const signupConfirm = document.getElementById("signupConfirm");
  const strengthLabel = document.getElementById("strengthLabel");
  const strengthBars = document.querySelectorAll(".s-bar");

  let pendingEmail = "";
  let resendTimer = null;
  let resendLeft = 0;

  function setError(el, msg) {
    if (!msg) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.textContent = msg;
    el.hidden = false;
  }

  function showView(view) {
    loginForm.hidden = view !== "login";
    signupForm.hidden = view !== "signup";
    otpForm.hidden = view !== "otp";
    forgotForm.hidden = view !== "forgot";
    resetForm.hidden = view !== "reset";
    authTabs.hidden = !(view === "login" || view === "signup");

    [authError, signupError, otpError, forgotError, resetError].forEach((e) => setError(e, ""));

    const isLogin = view === "login";
    tabLogin.classList.toggle("is-active", isLogin);
    tabLogin.setAttribute("aria-selected", String(isLogin));
    tabSignup.classList.toggle("is-active", !isLogin);
    tabSignup.setAttribute("aria-selected", String(!isLogin));

    if (view === "login") {
      authTitle.textContent = "Welcome back";
      authSubtitle.textContent = "Sign in to access your studio and credit analytics.";
      document.getElementById("loginEmail").focus();
    } else if (view === "signup") {
      authTitle.textContent = "Create your account";
      authSubtitle.textContent = "We’ll send a 6-digit code to verify your email.";
      document.getElementById("signupName").focus();
    } else if (view === "otp") {
      authTitle.textContent = "Verify your email";
      authSubtitle.textContent = `Enter the 6-digit code sent to ${pendingEmail}`;
      otpBoxes.forEach((b) => { b.value = ""; });
      if (otpBoxes[0]) otpBoxes[0].focus();
    } else if (view === "forgot") {
      authTitle.textContent = "Reset password";
      authSubtitle.textContent = "Enter your email to receive a 6-digit reset code.";
      document.getElementById("forgotEmail").focus();
    } else if (view === "reset") {
      authTitle.textContent = "Set a new password";
      authSubtitle.textContent = `Enter the 6-digit code sent to ${pendingEmail}`;
      document.getElementById("resetCode").focus();
    }
  }

  function startResendCooldown(seconds = 30) {
    if (resendTimer) clearInterval(resendTimer);
    resendLeft = seconds;
    resendOtpBtn.disabled = true;
    resendOtpBtn.textContent = `Resend in ${resendLeft}s`;
    resendTimer = setInterval(() => {
      resendLeft -= 1;
      if (resendLeft <= 0) {
        clearInterval(resendTimer);
        resendOtpBtn.disabled = false;
        resendOtpBtn.textContent = "Resend code";
      } else {
        resendOtpBtn.textContent = `Resend in ${resendLeft}s`;
      }
    }, 1000);
  }

  function getOtpCode() {
    return otpBoxes.map((b) => b.value.replace(/\D/g, "")).join("");
  }

  // Smooth 6-box OTP entry & paste support
  otpBoxes.forEach((box, idx) => {
    box.addEventListener("input", () => {
      box.value = box.value.replace(/\D/g, "").slice(0, 1);
      if (box.value && idx < otpBoxes.length - 1) {
        otpBoxes[idx + 1].focus();
      }
    });
    box.addEventListener("keydown", (evt) => {
      if (evt.key === "Backspace" && !box.value && idx > 0) {
        otpBoxes[idx - 1].focus();
      }
    });
    box.addEventListener("paste", (evt) => {
      const pasted = (evt.clipboardData || window.clipboardData).getData("text").replace(/\D/g, "").slice(0, 6);
      if (!pasted) return;
      evt.preventDefault();
      pasted.split("").forEach((ch, i) => {
        if (otpBoxes[i]) otpBoxes[i].value = ch;
      });
      const last = otpBoxes[Math.min(pasted.length, otpBoxes.length) - 1];
      if (last) last.focus();
    });
  });

  function scorePassword(pw) {
    if (!pw) return 0;
    let score = 0;
    if (pw.length >= 8) score += 1;
    if (/[A-Z]/.test(pw) && /[a-z]/.test(pw)) score += 1;
    if (/\d/.test(pw)) score += 1;
    if (/[^A-Za-z0-9]/.test(pw) || pw.length >= 12) score += 1;
    return Math.min(4, Math.max(1, score));
  }

  function updateStrength() {
    const pw = signupPassword.value || "";
    const sc = scorePassword(pw);
    const labels = ["Use 8+ chars with letters & numbers", "Weak", "Fair", "Good", "Strong"];
    const classes = ["", "is-weak", "is-fair", "is-good", "is-strong"];
    strengthBars.forEach((bar, i) => {
      bar.className = "s-bar" + (i < sc ? ` ${classes[sc]}` : "");
    });
    strengthLabel.textContent = pw ? `${labels[sc]} password` : labels[0];
    strengthLabel.className = `strength-label${pw ? " " + classes[sc] : ""}`;
  }

  document.querySelectorAll(".pw-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.dataset.target);
      if (!target) return;
      const show = target.type === "password";
      target.type = show ? "text" : "password";
      btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
      btn.querySelector(".eye-open").hidden = show;
      btn.querySelector(".eye-off").hidden = !show;
    });
  });

  tabLogin.addEventListener("click", () => showView("login"));
  tabSignup.addEventListener("click", () => showView("signup"));
  document.getElementById("switchToSignup").addEventListener("click", () => showView("signup"));
  document.getElementById("switchToLogin").addEventListener("click", () => showView("login"));
  document.getElementById("openForgotBtn").addEventListener("click", () => showView("forgot"));
  document.getElementById("otpBackBtn").addEventListener("click", () => showView("login"));
  document.getElementById("forgotBackBtn").addEventListener("click", () => showView("login"));
  document.getElementById("resetBackBtn").addEventListener("click", () => showView("login"));
  signupPassword.addEventListener("input", updateStrength);

  if (params.get("mode") === "signup") showView("signup");

  fetch("/api/config")
    .then((r) => r.json())
    .then((cfg) => {
      if (cfg.allow_signup === false) {
        authTabs.hidden = true;
        const sw = document.getElementById("switchToSignup");
        if (sw && sw.parentElement) sw.parentElement.hidden = true;
        showView("login");
      }
    })
    .catch(() => {});

  // Sign In
  loginForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    setError(authError, "");
    const email = (loginForm.elements.email.value || "").trim();
    const password = loginForm.elements.password.value || "";
    if (!email || !email.includes("@")) return setError(authError, "Please enter a valid email address.");
    if (!password) return setError(authError, "Please enter your password.");

    loginSubmit.disabled = true;
    loginSubmit.textContent = "Signing in...";
    const fd = new FormData();
    fd.append("email", email);
    fd.append("password", password);
    fd.append("remember_me", document.getElementById("rememberMe").checked ? "true" : "false");

    try {
      const res = await fetch("/api/auth/login", { method: "POST", body: fd });
      const data = await res.json();
      if (res.status === 403 && data.requires_verification) {
        pendingEmail = data.email || email;
        otpNotice.textContent = data.delivery_mode === "smtp"
          ? `Verification code sent to ${pendingEmail}.`
          : "SMTP not configured yet — check the server console for the 6-digit test code.";
        showView("otp");
        startResendCooldown(30);
        loginSubmit.disabled = false;
        loginSubmit.textContent = "Sign In";
        return;
      }
      if (!res.ok) {
        setError(authError, data.detail || "Incorrect email or password.");
        loginSubmit.disabled = false;
        loginSubmit.textContent = "Sign In";
        return;
      }
      window.location.href = safeNext;
    } catch {
      setError(authError, "Could not reach server. Please try again.");
      loginSubmit.disabled = false;
      loginSubmit.textContent = "Sign In";
    }
  });

  // Sign Up -> Sends 6-digit OTP
  signupForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    setError(signupError, "");
    const name = (signupForm.elements.name.value || "").trim();
    const email = (signupForm.elements.email.value || "").trim();
    const password = signupPassword.value || "";
    const confirm = signupConfirm.value || "";

    if (!name) return setError(signupError, "Please enter your full name.");
    if (!email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return setError(signupError, "Please enter a valid email address.");
    if (password.length < 8) return setError(signupError, "Password must be at least 8 characters long.");
    if (password !== confirm) return setError(signupError, "Passwords do not match.");

    signupSubmit.disabled = true;
    signupSubmit.textContent = "Sending code...";
    const fd = new FormData();
    fd.append("name", name);
    fd.append("email", email);
    fd.append("password", password);
    fd.append("confirm_password", confirm);

    try {
      const res = await fetch("/api/auth/register", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        setError(signupError, data.detail || "Could not create account.");
        signupSubmit.disabled = false;
        signupSubmit.textContent = "Send Verification Code";
        return;
      }
      pendingEmail = data.email || email;
      otpNotice.textContent = data.message || `Verification code sent to ${pendingEmail}.`;
      showView("otp");
      startResendCooldown(30);
    } catch {
      setError(signupError, "Could not reach server. Please try again.");
    } finally {
      signupSubmit.disabled = false;
      signupSubmit.textContent = "Send Verification Code";
    }
  });

  // Verify OTP
  otpForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    setError(otpError, "");
    const code = getOtpCode();
    if (code.length !== 6) return setError(otpError, "Enter all 6 digits of your verification code.");

    otpSubmit.disabled = true;
    otpSubmit.textContent = "Verifying...";
    const fd = new FormData();
    fd.append("email", pendingEmail);
    fd.append("code", code);

    try {
      const res = await fetch("/api/auth/verify-otp", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        setError(otpError, data.detail || "Verification failed.");
        otpSubmit.disabled = false;
        otpSubmit.textContent = "Verify & Sign In";
        return;
      }
      window.location.href = safeNext;
    } catch {
      setError(otpError, "Could not reach server. Please try again.");
      otpSubmit.disabled = false;
      otpSubmit.textContent = "Verify & Sign In";
    }
  });

  // Resend OTP
  resendOtpBtn.addEventListener("click", async () => {
    setError(otpError, "");
    const fd = new FormData();
    fd.append("email", pendingEmail);
    fd.append("purpose", "verify");
    try {
      const res = await fetch("/api/auth/resend-otp", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) return setError(otpError, data.detail || "Could not resend code.");
      otpNotice.textContent = data.message || "A new code was sent.";
      startResendCooldown(30);
    } catch {
      setError(otpError, "Could not reach server.");
    }
  });

  // Forgot Password
  forgotForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    setError(forgotError, "");
    const email = (forgotForm.elements.email.value || "").trim();
    if (!email || !email.includes("@")) return setError(forgotError, "Enter a valid email address.");

    forgotSubmit.disabled = true;
    forgotSubmit.textContent = "Sending...";
    const fd = new FormData();
    fd.append("email", email);
    try {
      const res = await fetch("/api/auth/forgot-password", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) return setError(forgotError, data.detail || "Could not send reset code.");
      pendingEmail = email;
      resetNotice.textContent = data.message || "Reset code sent.";
      showView("reset");
    } catch {
      setError(forgotError, "Could not reach server.");
    } finally {
      forgotSubmit.disabled = false;
      forgotSubmit.textContent = "Send Reset Code";
    }
  });

  // Reset Password
  resetForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    setError(resetError, "");
    const code = (document.getElementById("resetCode").value || "").replace(/\D/g, "");
    const pw = document.getElementById("resetPassword").value || "";
    const confirm = document.getElementById("resetConfirm").value || "";
    if (code.length !== 6) return setError(resetError, "Enter the 6-digit reset code.");
    if (pw.length < 8) return setError(resetError, "Password must be at least 8 characters.");
    if (pw !== confirm) return setError(resetError, "Passwords do not match.");

    resetSubmit.disabled = true;
    resetSubmit.textContent = "Updating...";
    const fd = new FormData();
    fd.append("email", pendingEmail);
    fd.append("code", code);
    fd.append("new_password", pw);
    fd.append("confirm_password", confirm);
    try {
      const res = await fetch("/api/auth/reset-password", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) return setError(resetError, data.detail || "Could not reset password.");
      window.location.href = safeNext;
    } catch {
      setError(resetError, "Could not reach server.");
    } finally {
      resetSubmit.disabled = false;
      resetSubmit.textContent = "Reset Password & Sign In";
    }
  });
})();
