from app.platforms.naukri import Naukri
from app.platforms.linkedin import LinkedIn
from app.platforms.instahyre import Instahyre
from app.platforms.hirist import Hirist
from app.platforms.foundit import Foundit
from app.platforms.cutshort import Cutshort
from app.platforms.indeed import Indeed
from app.platforms.wellfound import Wellfound

REGISTRY = {cls.name: cls for cls in (Naukri, LinkedIn, Instahyre, Hirist, Foundit, Cutshort, Indeed, Wellfound)}
