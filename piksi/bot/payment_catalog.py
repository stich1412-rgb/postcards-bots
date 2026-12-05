from dataclasses import dataclass
import time


AGREEMENT_URL = "https://telegra.ph/POLZOVATELSKOE-SOGLASHENIEleg-10-24"
PRIVACY_URL = "https://telegra.ph/POLITIKA-KONFIDENCIALNOSTI-10-24-106"
@dataclass(frozen=True)
class Package:
    generations: int
    rubles: int
    bonus_generations: int = 0
    expires_at: int | None = None
    badge: str | None = None

    def available(self, now: int | None = None) -> bool:
        return self.expires_at is None or (int(time.time()) if now is None else now) < self.expires_at

    @property
    def amount(self) -> str:
        return f"{self.rubles}.00"

    @property
    def label(self) -> str:
        if self.bonus_generations:
            paid_generations = self.generations - self.bonus_generations
            return (f"{paid_generations} генераций + {self.bonus_generations} в подарок "
                    f"— {self.rubles} ₽")
        remainder = self.generations % 100
        noun = (
            "генераций" if 11 <= remainder <= 14 else
            "генерация" if remainder % 10 == 1 else
            "генерации" if remainder % 10 in (2, 3, 4) else "генераций"
        )
        label = f"{self.generations} {noun} — {self.rubles} ₽"
        return f"{label} · {self.badge}" if self.badge else label


STANDARD_PACKAGES = {
    3: Package(3, 90),
    15: Package(15, 290, badge="экономия 35,6%"),
    30: Package(30, 490, badge="экономия 45,6%"),
}
PACKAGES = dict(STANDARD_PACKAGES)
STARTER_PACKAGE = STANDARD_PACKAGES[min(STANDARD_PACKAGES)]


def promo20_active(now: int | None = None) -> bool:
    return False


def available_packages(now: int | None = None) -> dict[int, Package]:
    return dict(STANDARD_PACKAGES)


def available_package(quantity: int, now: int | None = None) -> Package | None:
    return available_packages(now).get(quantity)
