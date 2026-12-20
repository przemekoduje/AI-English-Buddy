import { initializeApp, getApps, getApp } from 'firebase/app';
import {
  getAuth,
  GoogleAuthProvider,
  FacebookAuthProvider,
  OAuthProvider,
} from 'firebase/auth';

const firebaseConfig = {
  apiKey: process.env.REACT_APP_FIREBASE_API_KEY || 'AIzaSyBk_N1jMYLsW93Q3lmQC6lKHInJ7GJDEzo',
  authDomain: process.env.REACT_APP_FIREBASE_AUTH_DOMAIN || 'ai-english-buddy-150e5.firebaseapp.com',
  projectId: process.env.REACT_APP_FIREBASE_PROJECT_ID || 'ai-english-buddy-150e5',
  storageBucket: process.env.REACT_APP_FIREBASE_STORAGE_BUCKET || 'ai-english-buddy-150e5.firebasestorage.app',
  messagingSenderId: process.env.REACT_APP_FIREBASE_MESSAGING_SENDER_ID || '665075210565',
  appId: process.env.REACT_APP_FIREBASE_APP_ID || '1:665075210565:web:d66650f2065a62a29ac62c',
};

const app = getApps().length > 0 ? getApp() : initializeApp(firebaseConfig);
export const firebaseAuth = getAuth(app);

export const googleProvider = new GoogleAuthProvider();
googleProvider.setCustomParameters({ prompt: 'select_account' });

export const facebookProvider = new FacebookAuthProvider();
facebookProvider.addScope('email');
facebookProvider.addScope('public_profile');

export const linkedinProvider = new OAuthProvider('oidc.linkedin');
linkedinProvider.addScope('openid');
linkedinProvider.addScope('profile');
linkedinProvider.addScope('email');

// Przełączniki widoczności dostawców OAuth — włączane po dodaniu kluczy w Firebase Auth
export const SOCIAL_AUTH_CONFIG = {
  google: true,
  facebook: process.env.REACT_APP_ENABLE_FACEBOOK_AUTH === 'true',
  linkedin: process.env.REACT_APP_ENABLE_LINKEDIN_AUTH === 'true',
};
