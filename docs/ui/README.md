# Интерфейс

Стиль «Сад»: тёплый светлый фон, глубокий зелёный, засечки в заголовках и цифрах, пастельные плашки по смыслу
(тепло — персик, вода — небо, солнце — масло, растение — мята), мягкий объём. Шрифты Playfair Display и Nunito
(лицензия OFL) лежат в `web/fonts`. Тёмная тема — «ночной сад». Язык RU/EN.

Код интерфейса — одна страница [`web/index.html`](../../web/index.html), приложение для телефона —
`web/manifest.webmanifest` и `web/sw.js`.

## Экраны приложения

Снято в симуляторе (клубника, май, робот включён).

| Экран | Снимок |
|---|---|
| Выбор культуры | ![](screens/pick-crop.png) |
| Главная, компьютер | ![](screens/main-desktop.png) |
| Главная целиком | [screens/main-desktop-full.png](screens/main-desktop-full.png) |
| Главная, телефон | ![](screens/main-phone.png) |
| Режим панели для планшета (`/?panel=1`) | ![](screens/panel-tablet.png) |
| Настройки | ![](screens/settings.png) |
| Карточка «Робот» | ![](screens/robot-card.png) |
| Пульт подруливания | ![](screens/teleop.png) |
| Опыт A/B, кадр таймлапса | ![](screens/ab-trial.png) |

Ранняя версия интерфейса — [screens/early-version.png](screens/early-version.png).

## Макеты дизайна

Макеты делались на холсте дизайна в Claude, исходники — в [`design/source/`](design/source/) (HTML-файлы холста).
Выбран вариант E «Сад» — смесь «Ботаники» и «Дружелюбного».

| Макет | Снимок |
|---|---|
| E «Сад», телефон — главная | ![](design/Variant-E-Garden.png) |
| E «Сад», компьютер | ![](design/Variant-E-Garden-Desktop.png) |
| E «Сад» — агроном | ![](design/E-Agronomist.png) |
| E «Сад» — энергия | ![](design/E-Energy.png) |
| E «Сад» — культуры | ![](design/E-Crops.png) |
| Вариант B «Ботаника» | ![](design/Variant-B-Botanica.png) |
| Вариант C «Сигнал» | ![](design/Variant-C-Signal.png) |
| Вариант D «Дружелюбный» | ![](design/Variant-D-Friendly.png) |
| Первый вариант A, компьютер | [design/Main.png](design/Main.png) |
| Первый вариант A, телефон | [design/Phone-Home.png](design/Phone-Home.png), [агроном](design/Phone-Agronomist.png) |

Идея, которую стоит доделать: на телефоне разделить экран на четыре раздела с нижней панелью
(Теплица, Агроном, Энергия, Культуры) — как в макетах E.
