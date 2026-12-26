<template>
  <section class="system-settings">
    <h2>SwimTab Sync</h2>
    <p>Основной логин FTP даёт доступ ко всем соревнованиям. Для организатора создайте отдельную учётную запись FTP. В правах пользователя разрешите создание и замену athletes.html и athletes.json в папке нужного соревнования.</p>
    <p>После запуска Sync автоматически переключается между доступными соревнованиями. При нескольких совпадениях передача приостанавливается.</p>
    <p><a href="http://127.0.0.1:18765/" target="_blank" rel="noopener noreferrer">Открыть SwimTab Sync</a></p>
  </section>
</template>
<style scoped>
.system-settings{max-width:680px;background:#fff;border:1px solid var(--rule);border-radius:8px;padding:20px}
h2{margin:0;font-size:17px}
p{font-size:14px;line-height:1.55;color:#526b80}
a{color:var(--accent);font-weight:600}
</style>
