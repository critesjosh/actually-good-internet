const escape = (text) => text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

function mail(env, to, subject, says, url, otherwise) {
  return {
    from: { email: env.MAIL_FROM, name: env.APP_NAME },
    to,
    subject,
    text: `${says}\n\n${url}\n\n${otherwise}\n`,
    html: `<p>${escape(says)}</p><p><a href="${escape(url)}">${escape(subject)}</a></p><p>${escape(otherwise)}</p>`,
  };
}

export const newMail = (env, to, url) =>
  mail(env, to, "Finish creating your account", `Choose a password to start using ${env.APP_NAME}. The link works for an hour.`, url, "If you didn’t sign up, ignore this email.");

export const resetMail = (env, to, url) =>
  mail(env, to, "Choose a new password", `Someone asked for a new password for your ${env.APP_NAME} account, or tried to sign up with this address again. To keep your password, just sign in with it. To choose a new one, use this link within an hour.`, url, "If it wasn’t you, ignore this email. Nothing has changed.");
